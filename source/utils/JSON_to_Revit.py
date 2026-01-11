import sys
import json
import math
import os
import datetime
import traceback
import System.Collections.Generic as SCG

# ========================================================
# CONFIGURATION
# ========================================================
TARGET_STAGE = 6

user_home = os.environ['USERPROFILE']
desktop = os.path.join(user_home, "Desktop")
if not os.path.exists(desktop): desktop = os.path.join(user_home, "OneDrive", "Desktop")
LOG_FILE = os.path.join(desktop, "Revit_Construction_Log.txt")


# ========================================================
# HELPER: LOGGING
# ========================================================
def log(msg):
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    entry = "[{}] {}".format(ts, msg)
    print(entry)
    try:
        with open(LOG_FILE, 'a') as f:
            f.write(entry + "\n")
    except:
        pass


def log_error(context, error_obj):
    msg = "ERROR in {}: {}".format(context, error_obj)
    tb = traceback.format_exc()
    log(msg)
    log("TRACEBACK:\n" + tb)
    log("------------------------------------------------")


# ========================================================
# PART 1: THE UNIFIED MATRIX (FIXED)
# ========================================================
def cross_product(a, b):
    return [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0]
    ]


def get_global_vertices(geom_data):
    """
    HULC Coordinate System Re-derivation:
    - Origin: Given by 'position' [x, y, z]
    - Azimuth (Az): 0=South, 90=East, 180=North, 270=West.
    - Tilt (T): 0=Flat(Up), 90=Vertical.
    - Polygon: CCW sequence.
    - Normal (N): Derived from Az/Tilt.
    - Local X (Vx): Horizontal vector on the face.
    - Local Y (Vy): Vector 'up' the face (perp to Vx and N).
    """
    pos = geom_data.get('position', [0, 0, 0])
    az_deg = geom_data.get('azimuth', 0)
    tilt_deg = geom_data.get('tilt', 90)
    polygon = geom_data.get('polygon', [])

    az_rad = math.radians(az_deg)
    tilt_rad = math.radians(tilt_deg)

    # 1. Calculate Normal Vector (N)
    # HULC Azimuth 0 is South (0, -1, 0)
    # n_x = sin(Az) * sin(Tilt)
    # n_y = -cos(Az) * sin(Tilt)  (Negative because 0 deg is -Y)
    # n_z = cos(Tilt)
    nx = math.sin(az_rad) * math.sin(tilt_rad)
    ny = -math.cos(az_rad) * math.sin(tilt_rad)
    nz = math.cos(tilt_rad)
    normal = [nx, ny, nz]

    # 2. Calculate Local X (Vx) - The "Horizontal" base vector
    # If Az=0 (South), Surface faces South. Local X usually runs West->East.
    # We use vector math: Vx is perpendicular to Global Z and Normal?
    # Simpler: Rotation of East vector (1,0,0) by Azimuth?
    # Let's derive from Azimuth definition directly.
    # Az=0 -> Vx=(1,0,0) [East]
    # Az=90 -> Vx=(0,1,0) [North]
    vx = [math.cos(az_rad), math.sin(az_rad), 0]

    # 3. Calculate Local Y (Vy) - The "Up/Slope" vector
    # Vy = Normal x Vx (Right Hand Rule: X cross Y = Z(Normal)? No.)
    # Screwdriver Rule: X -> Y is CCW, Normal sticks Out (Z).
    # So X cross Y = Normal.
    # Therefore Y = Normal cross X.
    vy = cross_product(normal, vx)

    # 4. Transform Points
    global_pts = []
    for px, py in polygon:
        # P_global = Origin + (px * Vx) + (py * Vy)
        gx = pos[0] + (px * vx[0]) + (py * vy[0])
        gy = pos[1] + (px * vx[1]) + (py * vy[1])
        gz = pos[2] + (px * vx[2]) + (py * vy[2])
        global_pts.append((gx, gy, gz))

    return global_pts, normal


# ========================================================
# PART 2: DATA PARSER
# ========================================================
class DataParser:
    def __init__(self, json_data):
        self.data = json_data
        self.mat_map = {m['id']: m for m in self.data.get('materials', [])}
        self.cons_map = {}
        raw_cons = self.data.get('cons', {})
        if isinstance(raw_cons, dict):
            for key, val in raw_cons.items():
                if isinstance(val, list):
                    for c in val: self.cons_map[c['id']] = c
        elif isinstance(raw_cons, list):
            for c in raw_cons: self.cons_map[c['id']] = c

    def get_elements_by_phase(self):
        phases = {1: [], 2: [], 3: [], 4: [], 5: [], 6: []}
        space_map = {s['id']: s for s in self.data.get('spaces', [])}

        for w in self.data.get('walls', []):
            try:
                s_id = w.get('space')
                space = space_map.get(s_id, {})
                s_name = space.get('name', '')
                tilt = w.get('geometry', {}).get('tilt', 90)

                # Get Points AND Normal
                pts_3d, normal = get_global_vertices(w['geometry'])

                c_id = w.get('cons')
                cons = self.cons_map.get(c_id, {})
                layers = []
                total_width = 0.0
                for l in cons.get('layers', []):
                    m = self.mat_map.get(l['material'], {})
                    w_layer = l.get('e', 0.1)
                    total_width += w_layer
                    layers.append({'name': m.get('name', 'Mat'), 'width': w_layer})

                elem = {
                    'name': w.get('name'),
                    'type_name': cons.get('name', 'Default'),
                    'layers': layers,
                    'total_width': total_width,
                    'tilt': tilt,
                    'pts': pts_3d,
                    'normal': normal
                }

                if "P01" in s_name:
                    if tilt == 180:
                        phases[1].append(elem)
                    else:
                        phases[2].append(elem)
                elif "P02" in s_name:
                    if tilt == 180:
                        phases[3].append(elem)
                    elif tilt == 0:
                        phases[5].append(elem)
                    else:
                        phases[4].append(elem)
                elif "P03" in s_name:
                    phases[6].append(elem)
            except:
                continue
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

    def get_safe_name(element):
        try:
            p = element.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
            if p and p.HasValue: return p.AsString()
            p = element.get_Parameter(BuiltInParameter.ALL_MODEL_TYPE_NAME)
            if p and p.HasValue: return p.AsString()
            return element.Name
        except:
            return "Unknown_Element"

    def m2ft(m):
        return m * 3.28084

    def get_level(z_meters):
        z_ft = m2ft(z_meters)
        for l in FilteredElementCollector(doc).OfClass(Level):
            if abs(l.Elevation - z_ft) < 0.1: return l.Id
        l = Level.Create(doc, z_ft)
        l.Name = "Nivel {:.2f}m".format(z_meters)
        return l.Id

    def ensure_type(name, layers, kind):
        try:
            col = FilteredElementCollector(doc)
            if kind == 'Wall':
                col.OfClass(WallType).WhereElementIsElementType()
            elif kind == 'Floor':
                col.OfClass(FloorType).WhereElementIsElementType()
            elif kind == 'Roof':
                col.OfClass(RoofType).WhereElementIsElementType()

            for t in col:
                if get_safe_name(t) == name: return t.Id

            template = None
            for t in col:
                t_fam = ""
                try:
                    t_fam = t.FamilyName
                except:
                    pass
                if t_fam == "Basic Wall" or kind != 'Wall':
                    template = t
                    break

            if not template: template = col.FirstElement()
            if not template: return None

            new_t = template.Duplicate(name)
            struct = new_t.GetCompoundStructure()
            if not struct: return new_t.Id

            cs_layers = []
            invalid_id = ElementId(-1)

            for l in layers:
                w = m2ft(l['width'])
                if w < 0.01: w = 0.01
                layer = CompoundStructureLayer(w, MaterialFunctionAssignment.Structure, invalid_id)
                cs_layers.append(layer)

            struct.SetLayers(cs_layers)
            new_t.SetCompoundStructure(struct)
            return new_t.Id

        except Exception as e:
            log_error("Type Creation ({})".format(name), e)
            return None

    # --- MAIN LOOP ---
    try:
        log("Reading JSON: " + json_path)
        with open(json_path, 'r') as f:
            data = json.load(f)
        parser = DataParser(data)
        phased_data = parser.get_elements_by_phase()
    except Exception as e:
        log_error("JSON Parse", e)
        return

    log("=== STARTING BUILD STAGE {} ===".format(max_stage))

    for stg in range(1, max_stage + 1):
        elements = phased_data[stg]
        log("Stage {}: {} elements".format(stg, len(elements)))

        for e in elements:
            try:
                # 1. Prepare Points
                pts = [XYZ(round(m2ft(p[0]), 4), round(m2ft(p[1]), 4), round(m2ft(p[2]), 4)) for p in e['pts']]
                zs = [p.Z for p in pts]
                min_z = min(zs)
                level_id = get_level(min_z / 3.28084)

                # Normal for offset calculation
                norm = e['normal']
                # Invert normal for "Inward" offset (HULC defines Outer Face)
                offset_vec = XYZ(-norm[0], -norm[1], -norm[2])

                # ===========================
                # WALLS
                # ===========================
                if abs(e['tilt'] - 90) < 1.0:
                    t_id = ensure_type(e['type_name'], e['layers'], 'Wall')
                    if not t_id: continue

                    # Offset Points INWARDS
                    w_m = e['total_width']
                    w_ft = m2ft(w_m)
                    offset_dist = w_ft / 2.0

                    # Only offset X/Y, keep Z (height) same for base curve
                    # Actually, we offset the line.
                    p1, p2 = pts[0], pts[1]
                    if len(pts) > 2:
                        sorted_pts = sorted(pts, key=lambda p: p.Z)
                        p1 = sorted_pts[0]
                        # Find the next point at the same Z level (the base line)
                        for c in sorted_pts[1:]:
                            if abs(c.Z - p1.Z) < 0.1:
                                p2 = c;
                                break

                    # Apply offset vector
                    off_v = XYZ(offset_vec.X * offset_dist, offset_vec.Y * offset_dist, 0)
                    p1_off = p1.Add(off_v)
                    p2_off = p2.Add(off_v)

                    line = Line.CreateBound(p1_off, p2_off)

                    # Height
                    height = max(zs) - min_z
                    if height < 0.1: height = 10.0  # Fallback

                    Wall.Create(doc, line, t_id, level_id, height, 0.0, False, False)
                    log("Built Wall: " + e['name'])

                # ===========================
                # FLOORS
                # ===========================
                elif e['tilt'] > 170 or e['tilt'] < 10:
                    t_id = ensure_type(e['type_name'], e['layers'], 'Floor')
                    if not t_id: continue

                    loop_pts = [XYZ(p.X, p.Y, min_z) for p in pts]
                    if not loop_pts[0].IsAlmostEqualTo(loop_pts[-1]): loop_pts.append(loop_pts[0])
                    loop = CurveLoop()
                    for i in range(len(loop_pts) - 1):
                        loop.Append(Line.CreateBound(loop_pts[i], loop_pts[i + 1]))

                    Floor.Create(doc, [loop], t_id, level_id)
                    log("Built Floor: " + e['name'])

                # ===========================
                # ROOFS
                # ===========================
                elif 10 <= e['tilt'] <= 170:
                    t_id = ensure_type(e['type_name'], e['layers'], 'Roof')
                    if not t_id: continue

                    # Flatten points to footprint
                    flat_pts = [XYZ(p.X, p.Y, min_z) for p in pts]
                    if not flat_pts[0].IsAlmostEqualTo(flat_pts[-1]): flat_pts.append(flat_pts[0])

                    footprint = CurveLoop()
                    for i in range(len(flat_pts) - 1):
                        footprint.Append(Line.CreateBound(flat_pts[i], flat_pts[i + 1]))

                    # Create Roof (Hybrid API)
                    try:
                        loops = SCG.List[CurveLoop]()
                        loops.Add(footprint)
                        model_curves = FootPrintRoof.Create(doc, loops, level_id, t_id)
                    except AttributeError:
                        c_array = CurveArray()
                        for c in footprint: c_array.Append(c)
                        model_curves = ModelCurveArray()
                        doc.Create.NewFootPrintRoof(c_array, doc.GetElement(level_id), doc.GetElement(t_id),
                                                    model_curves)

                    doc.Regenerate()

                    # FIND LOWEST EDGE
                    min_curve_z = 99999
                    lowest_curve = None

                    # First pass: find absolute min Z of the geometry
                    # (We already have min_z from points)

                    slope_rad = e['tilt'] * (math.pi / 180.0)

                    for mc in model_curves:
                        c = mc.GeometryCurve
                        # Check mid point Z
                        mid_z = (c.GetEndPoint(0).Z + c.GetEndPoint(1).Z) / 2.0

                        # Only consider horizontal lines for slope!
                        p0 = c.GetEndPoint(0)
                        p1 = c.GetEndPoint(1)
                        is_horizontal = abs(p0.Z - p1.Z) < 0.01

                        # We want the line that is at the BOTTOM (approx min_z) and HORIZONTAL
                        if is_horizontal and abs(mid_z - min_z) < 0.2:
                            mc.DefinesSlope = True
                            try:
                                mc.SlopeAngle = slope_rad
                            except:
                                pass

                    log("Built Sloped Roof: " + e['name'])

            except Exception as ex:
                log_error("Element " + e.get('name', '?'), ex)

    TransactionManager.Instance.TransactionTaskDone()
    return "Done. Check Log: " + LOG_FILE


file_path = IN[0]
OUT = build_model(file_path, TARGET_STAGE)
print("Done")