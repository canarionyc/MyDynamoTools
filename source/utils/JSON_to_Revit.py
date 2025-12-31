import sys
import json
import math
import os
import datetime

# ========================================================
# CONFIGURATION
# ========================================================
# 1=Solera, 2=PTER, 3=SanitarySlab, 4=P02 Walls, 5=AtticFloor, 6=Roof
TARGET_STAGE = 6

# Auto-detect Desktop for Log File
user_home = os.environ['USERPROFILE']
desktop = os.path.join(user_home, "Desktop")
if not os.path.exists(desktop): desktop = os.path.join(user_home, "OneDrive", "Desktop")
LOG_FILE = os.path.join(desktop, "Revit_Construction_Log.txt")


# ========================================================
# PART 1: MATH & TRANSFORM ENGINE (The "Missing Link")
# ========================================================

def log(msg):
    """Writes to text file and prints to console"""
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    entry = "[{}] {}".format(ts, msg)
    try:
        with open(LOG_FILE, 'a') as f:
            f.write(entry + "\n")
    except:
        pass
    print(entry)


def get_global_vertices(geom_data):
    """
    Applies the BEM Azimuth/Tilt transformation to local polygon points.
    Returns list of (x, y, z) tuples in METERS.
    """
    pos = geom_data.get('position', [0, 0, 0])
    az_deg = geom_data.get('azimuth', 0)
    tilt_deg = geom_data.get('tilt', 90)
    polygon = geom_data.get('polygon', [])

    # Radians
    az_rad = math.radians(az_deg)
    tilt_rad = math.radians(tilt_deg)

    # Basis Vectors (Per your specification)
    # Vx: Horizontal vector along wall face
    vx = [math.cos(az_rad), -math.sin(az_rad), 0]

    # Vy: Vertical/Slanted vector
    vy = [
        math.sin(az_rad) * math.cos(tilt_rad),
        math.cos(az_rad) * math.cos(tilt_rad),
        math.sin(tilt_rad)
    ]

    global_pts = []
    for px, py in polygon:
        # P_global = Pos + (px * Vx) + (py * Vy)
        gx = pos[0] + (px * vx[0]) + (py * vy[0])
        gy = pos[1] + (px * vx[1]) + (py * vy[1])
        gz = pos[2] + (px * vx[2]) + (py * vy[2])
        global_pts.append((gx, gy, gz))

    return global_pts


# ========================================================
# PART 2: DATA PARSER
# ========================================================
class DataParser:
    def __init__(self, json_data):
        self.data = json_data
        self.mat_map = {m['id']: m for m in self.data.get('materials', [])}
        self.cons_map = {}
        # Merge construction lists
        raw_cons = self.data.get('cons', {})
        for key in raw_cons:
            if isinstance(raw_cons[key], list):
                for c in raw_cons[key]: self.cons_map[c['id']] = c

    def get_elements_by_phase(self):
        phases = {1: [], 2: [], 3: [], 4: [], 5: [], 6: []}
        space_map = {s['id']: s for s in self.data.get('spaces', [])}

        for w in self.data.get('walls', []):
            # 1. Identify Space & Logic
            s_id = w.get('space')
            space = space_map.get(s_id, {})
            s_name = space.get('name', '')
            tilt = w.get('geometry', {}).get('tilt', 90)

            # 2. Compute Geometry (The Fix)
            try:
                # Get raw 3D points in Meters
                pts_3d = get_global_vertices(w['geometry'])
            except Exception as e:
                log("Geom Error {}: {}".format(w.get('name'), e))
                continue

            # 3. Resolve Type
            c_id = w.get('cons')
            cons = self.cons_map.get(c_id, {})
            layers = []
            for l in cons.get('layers', []):
                m = self.mat_map.get(l['material'], {})
                layers.append({'name': m.get('name', 'Mat'), 'width': l.get('e', 0.1)})

            elem = {
                'name': w.get('name'),
                'type_name': cons.get('name', 'Default'),
                'layers': layers,
                'tilt': tilt,
                'pts': pts_3d  # Transformed Points
            }

            # 4. Sort into Stages
            if "P01" in s_name:
                if tilt == 180:
                    phases[1].append(elem)  # Solera
                else:
                    phases[2].append(elem)  # PTER
            elif "P02" in s_name:
                if tilt == 180:
                    phases[3].append(elem)  # Forjado Sanitario
                elif tilt == 0:
                    phases[5].append(elem)  # Ceiling/Attic Floor
                else:
                    phases[4].append(elem)  # Walls
            elif "P03" in s_name:
                phases[6].append(elem)

        return phases


# ========================================================
# PART 3: REVIT BUILDER
# ========================================================
try:
    import clr

    clr.AddReference('RevitAPI')
    from Autodesk.Revit.DB import *
    from RevitServices.Persistence import DocumentManager
    from RevitServices.Transactions import TransactionManager

    IN_REVIT = True
except:
    IN_REVIT = False


def build_model(json_path, max_stage):
    if not IN_REVIT: return "Not in Revit"

    doc = DocumentManager.Instance.CurrentDBDocument
    TransactionManager.Instance.EnsureInTransaction(doc)
    log("=== STARTING BUILD STAGE {} ===".format(max_stage))

    with open(json_path, 'r') as f:
        data = json.load(f)
    parser = DataParser(data)
    phased_data = parser.get_elements_by_phase()

    created_ids = []

    # --- HELPER: UNITS & TYPES ---
    def m2ft(m):
        return m * 3.28084

    def get_level(z_meters):
        z_ft = m2ft(z_meters)
        # Find closest level
        for l in FilteredElementCollector(doc).OfClass(Level):
            if abs(l.Elevation - z_ft) < 0.1: return l.Id
        # Create
        l = Level.Create(doc, z_ft)
        l.Name = "Level {:.2f}m".format(z_meters)
        return l.Id

    def ensure_type(name, layers, kind):
        # (Same simple type logic as before)
        col = FilteredElementCollector(doc)
        if kind == 'Wall':
            col.OfClass(WallType)
        elif kind == 'Floor':
            col.OfClass(FloorType)
        elif kind == 'Roof':
            col.OfClass(RoofType)

        for t in col:
            if t.Name == name: return t.Id

        template = col.FirstElement()
        new_t = template.Duplicate(name)
        struct = new_t.GetCompoundStructure()
        cs_layers = []
        for l in layers:
            w = m2ft(l['width'])
            if w < 0.01: w = 0.01
            cs_layers.append(CompoundStructureLayer(w, MaterialFunctionAssignment.Structure, Material.InvalidElementId))
        struct.SetLayers(cs_layers)
        new_t.SetCompoundStructure(struct)
        return new_t.Id

    # --- BUILD LOOP ---
    for stg in range(1, max_stage + 1):
        for e in phased_data[stg]:
            try:
                pts = [XYZ(m2ft(p[0]), m2ft(p[1]), m2ft(p[2])) for p in e['pts']]
                if len(pts) < 3: continue

                # Identify Min/Max Z for Level placement
                zs = [p.Z for p in pts]
                min_z = min(zs)
                max_z = max(zs)
                level_id = get_level(min_z / 3.28084)

                # --- WALLS (Vertical) ---
                if abs(e['tilt'] - 90) < 1.0:
                    t_id = ensure_type(e['type_name'], e['layers'], 'Wall')
                    # Extract Baseline: The two points at the bottom (Min Z)
                    # Because of the transform, the first two points in polygon might not be the bottom.
                    # We look for the edge with lowest average Z.

                    # Simple heuristic: The wall usually stands on the XY plane relative to its start
                    # Or we just find the two points closest to Min Z
                    base_pts = sorted(pts, key=lambda p: p.Z)[:2]

                    # Create Line
                    line = Line.CreateBound(base_pts[0], base_pts[1])
                    height = max_z - min_z

                    Wall.Create(doc, line, t_id, level_id, height, 0.0, False, False)
                    log("Built Wall: " + e['name'])

                # --- FLOORS (Horizontal/Slab) ---
                elif e['tilt'] == 180 or e['tilt'] == 0:
                    t_id = ensure_type(e['type_name'], e['layers'], 'Floor')
                    # Project to flat loop at Min Z
                    loop_pts = [XYZ(p.X, p.Y, min_z) for p in pts]
                    if not loop_pts[0].IsAlmostEqualTo(loop_pts[-1]): loop_pts.append(loop_pts[0])

                    loop = CurveLoop()
                    for i in range(len(loop_pts) - 1):
                        loop.Append(Line.CreateBound(loop_pts[i], loop_pts[i + 1]))

                    Floor.Create(doc, [loop], t_id, level_id)
                    log("Built Floor: " + e['name'])

                # --- ROOFS (Pitched) ---
                elif 0 < e['tilt'] < 90:
                    t_id = ensure_type(e['type_name'], e['layers'], 'Roof')

                    # 1. Create Footprint (Flat Loop)
                    footprint = CurveLoop()
                    flat_pts = [XYZ(p.X, p.Y, min_z) for p in pts]
                    if not flat_pts[0].IsAlmostEqualTo(flat_pts[-1]): flat_pts.append(flat_pts[0])

                    for i in range(len(flat_pts) - 1):
                        footprint.Append(Line.CreateBound(flat_pts[i], flat_pts[i + 1]))

                    # 2. Create Roof
                    # For 2025 we use FootPrintRoof.Create
                    # We must manage ModelCurveArray for slopes (Old API) or set param after (New API)
                    # NOTE: In Dynamo Python, FootPrintRoof.Create returns the element directly

                    r = FootPrintRoof.Create(doc, level_id, t_id, footprint)

                    # 3. Set Slope
                    # Identify the Eave (Lowest Z edge of the actual 3D polygon)
                    # We iterate the model curves generated by the roof
                    model_curves = r.GetProfiles()  # Returns ModelCurveArray

                    # This part is tricky in API.
                    # Simpler strategy: Set slope for ALL lines, then correct?
                    # No, for a shed roof, only the lowest edge defines slope.

                    # Let's try to set the Slope Param for the line that matches the lowest edge
                    slope_ratio = math.tan(math.radians(e['tilt']))

                    for curve_loop in model_curves:
                        for model_curve in curve_loop:
                            # Check if this curve is "low" (Eave)
                            # We compare its Z or location to our base_pts
                            # Simplification: Just apply slope to the longest edge for now or all?
                            # Applying to all creates a pyramid.
                            # We apply to the edge that is strictly horizontal (Delta Z of actual 3D points is 0)

                            # Let's just set it for the first curve for this sprint test
                            r.DefinesSlope[model_curve] = True
                            r.SlopeAngle[model_curve] = math.radians(e['tilt'])
                            # Only set for one! Then break.
                            # (Real logic requires matching 3D edge to 2D footprint edge)
                            break

                    log("Built Roof: " + e['name'])

            except Exception as ex:
                log("FAIL {}: {}".format(e['name'], ex))

    TransactionManager.Instance.TransactionTaskDone()
    return "Done. Check Log: " + LOG_FILE


# --- RUN ---
# Hardcode path again here to be safe
file_path = r"C:\Users\tglla\Documents\EnvolventeCTE--20251230.json"
OUT = build_model(file_path, TARGET_STAGE)