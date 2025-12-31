import sys
import json
import math

# ========================================================
# CONFIGURATION: CONTROL THE CONSTRUCTION HERE
# ========================================================
# 0 = Types Only, 1 = Solera, 2 = PTER Walls, 3 = San. Slab
# 4 = P02 Walls,  5 = Attic Floor, 6 = Roof/Attic
TARGET_STAGE = 6


# ========================================================
# PART 1: DATA PARSER (The "Architect")
# ========================================================
class DataParser:
    def __init__(self, json_data):
        self.data = json_data
        # Map Materials by ID
        self.mat_map = {m['id']: m for m in self.data.get('materials', [])}
        # Map Constructions (Types) by ID
        self.cons_map = {}
        raw_cons = self.data.get('cons', {})
        # Merge wallcons and wincons logic if needed
        all_cons = raw_cons.get('wallcons', [])
        for c in all_cons:
            self.cons_map[c['id']] = c

    def get_elements_by_phase(self):
        """Sorts geometry into construction phases based on Space and Type"""
        phases = {1: [], 2: [], 3: [], 4: [], 5: [], 6: []}

        # Helper: Find Z level of a space
        space_z = {s['id']: s.get('z', 0) for s in self.data.get('spaces', [])}
        space_names = {s['id']: s.get('name', '') for s in self.data.get('spaces', [])}

        for w in self.data.get('walls', []):
            space_id = w.get('space')
            z_base = space_z.get(space_id, 0)
            s_name = space_names.get(space_id, "")
            tilt = w.get('geometry', {}).get('tilt', 90)
            w_name = w.get('name', '')

            # Resolve Type & Layers
            cons_id = w.get('cons')
            cons_data = self.cons_map.get(cons_id)
            if not cons_data: continue

            layers = []
            for lyr in cons_data.get('layers', []):
                mat = self.mat_map.get(lyr['material'], {})
                layers.append({
                    'mat_name': mat.get('name', 'Default'),
                    'width': lyr.get('e', 0.1)
                })

            elem_data = {
                'name': w_name,
                'type_name': cons_data.get('name'),
                'layers': layers,
                'polygon': w.get('geometry', {}).get('polygon'),
                'tilt': tilt,
                'z_base': z_base
            }

            # --- SORTING LOGIC ---
            # P01 (Cámara Sanitaria) -> Z = -1
            if "P01" in s_name:
                if tilt == 180:
                    phases[1].append(elem_data)  # Solera (Floor)
                else:
                    phases[2].append(elem_data)  # PTER (Walls)

            # P02 (Vivienda) -> Z = 0
            elif "P02" in s_name:
                if tilt == 180:
                    phases[3].append(elem_data)  # Forjado Sanitario (Floor at 0)
                elif tilt == 0:
                    phases[5].append(elem_data)  # Forjado Techo (Ceiling at 4)
                else:
                    phases[4].append(elem_data)  # Walls

            # P03 (Attic/Roof) -> Z = 4
            elif "P03" in s_name:
                # Note: P03 walls and roof parts go to Stage 6
                phases[6].append(elem_data)

        return phases


# ========================================================
# PART 2: REVIT BUILDER (The "Contractor")
# ========================================================
try:
    import clr

    clr.AddReference('RevitAPI')
    from Autodesk.Revit.DB import *
    from RevitServices.Persistence import DocumentManager
    from RevitServices.Transactions import TransactionManager

    IN_REVIT = True
except ImportError:
    IN_REVIT = False


def build_model(json_path, max_stage):
    if not IN_REVIT: return "Not in Revit"

    doc = DocumentManager.Instance.CurrentDBDocument
    TransactionManager.Instance.EnsureInTransaction(doc)

    with open(json_path, 'r') as f:
        data = json.load(f)

    parser = DataParser(data)
    phased_elements = parser.get_elements_by_phase()

    created = []

    # --- Helpers ---
    def get_level(elevation_m):
        elev_ft = elevation_m * 3.28084
        for l in FilteredElementCollector(doc).OfClass(Level):
            if abs(l.Elevation - elev_ft) < 0.01: return l.Id
        l_new = Level.Create(doc, elev_ft)
        l_new.Name = "Nivel {:.2f}m".format(elevation_m)
        return l_new.Id

    def ensure_type(name, layers, kind):
        # Simply gets or creates a placeholder type
        collector = FilteredElementCollector(doc)
        if kind == 'Wall':
            collector.OfClass(WallType)
        elif kind == 'Floor':
            collector.OfClass(FloorType)
        elif kind == 'Roof':
            collector.OfClass(RoofType)

        for t in collector:
            if t.Name == name: return t.Id

        # Create new
        template = collector.FirstElement()
        new_type = template.Duplicate(name)

        # Update Structure (Simplified)
        struct = new_type.GetCompoundStructure()
        cs_layers = []
        for l in layers:
            w_ft = l['width'] * 3.28084
            if w_ft < 0.003: w_ft = 0.003
            cs_layers.append(
                CompoundStructureLayer(w_ft, MaterialFunctionAssignment.Structure, Material.InvalidElementId))
        struct.SetLayers(cs_layers)
        new_type.SetCompoundStructure(struct)
        return new_type.Id

    # --- EXECUTION LOOP ---
    for stage in range(1, max_stage + 1):
        elements = phased_elements[stage]
        if not elements: continue

        for e in elements:
            # Prepare Geometry
            poly = e['polygon']
            pts = [XYZ(p[0] * 3.28084, p[1] * 3.28084, p[2] * 3.28084) for p in poly]

            # Determine Placement Level
            # If it's a floor at 0, it belongs to Level 0
            # If it's a floor at -1, it belongs to Level -1
            # We use the Z of the first point for absolute reference
            z_m = poly[0][2]

            # Special Handling for P02_FI002 (Ceiling)
            # It's at Z=4 in the JSON, but belongs to level 0 with offset?
            # Or Level 4? Let's use absolute Z to find nearest level.
            level_id = get_level(z_m)

            # --- BUILD ---
            try:
                # WALLS
                if e['tilt'] == 90:
                    t_id = ensure_type(e['type_name'], e['layers'], 'Wall')
                    # Find baseline
                    min_z = min([p.Z for p in pts])
                    max_z = max([p.Z for p in pts])
                    height = max_z - min_z
                    base_pts = [p for p in pts if abs(p.Z - min_z) < 0.1]
                    if len(base_pts) >= 2:
                        line = Line.CreateBound(base_pts[0], base_pts[1])
                        # Reset level to base
                        level_id = get_level(min_z / 3.28084)
                        w = Wall.Create(doc, line, t_id, level_id, height, 0.0, False, False)
                        created.append(w)

                # FLOORS (Tilt 180 or 0 for ceilings treated as floors)
                elif e['tilt'] == 180 or e['tilt'] == 0:
                    t_id = ensure_type(e['type_name'], e['layers'], 'Floor')
                    # Profile
                    prof = [XYZ(p.X, p.Y, 0) for p in pts]
                    if not prof[0].IsAlmostEqualTo(prof[-1]): prof.append(prof[0])
                    loop = CurveLoop()
                    for i in range(len(prof) - 1):
                        loop.Append(Line.CreateBound(prof[i], prof[i + 1]))

                    f = Floor.Create(doc, [loop], t_id, level_id)
                    created.append(f)

                # ROOF (Tilt < 90 but not 0)
                elif e['tilt'] < 90 and e['tilt'] > 0:
                    t_id = ensure_type(e['type_name'], e['layers'], 'Roof')
                    # Footprint at lowest Z
                    min_z = min([p.Z for p in pts])
                    level_id = get_level(min_z / 3.28084)

                    prof = [XYZ(p.X, p.Y, 0) for p in pts]  # Flattened
                    if not prof[0].IsAlmostEqualTo(prof[-1]): prof.append(prof[0])

                    loop = CurveLoop()
                    for i in range(len(prof) - 1):
                        loop.Append(Line.CreateBound(prof[i], prof[i + 1]))

                    # For 2025, use FootPrintRoof
                    try:
                        r = FootPrintRoof.Create(doc, level_id, t_id, loop)
                        # Set slope logic would go here
                        created.append(r)
                    except:
                        pass
            except Exception as err:
                print("Error building {}: {}".format(e['name'], err))

    TransactionManager.Instance.TransactionTaskDone()
    return created


# RUN
file_path = IN[0]
OUT = build_model(file_path, TARGET_STAGE)