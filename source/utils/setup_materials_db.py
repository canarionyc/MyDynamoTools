# -*- coding: utf-8 -*-
import sys
import clr
import traceback

try:
    clr.AddReference('RevitAPI')
    clr.AddReference('RevitServices')
    from Autodesk.Revit.DB import *
    from RevitServices.Persistence import DocumentManager
    from RevitServices.Transactions import TransactionManager

    doc = DocumentManager.Instance.CurrentDBDocument
    IN_REVIT = True
except ImportError:
    IN_REVIT = False
    print("This script must be run inside Revit.")

# ========================================================
# PDF SOURCE OF TRUTH
# ========================================================
PDF_CONSTRUCTIONS = {
    "MURO EXTERIOR": {
        "category": "Wall",
        "layers": [
            ("Mortero de cemento", 0.03, 0.550),
            ("EPS Poliestireno", 0.14, 0.038),
            ("1 pie LP métrico o catalán", 0.24, 0.667),
            ("Mortero de cemento", 0.01, 0.550),
            ("Cámara de aire sin ventilar vertical", 0.05, 0.180),
            ("Placa de yeso laminado", 0.015, 0.250),
            ("Placa de yeso laminado", 0.015, 0.250)
        ]
    },
    "MURO DE CÁMARA SANITARIA": {
        "category": "Wall",
        "layers": [
            ("Betún fieltro o lámina", 0.009, 0.230),
            ("1 pie LP métrico o catalán", 0.24, 0.667)
        ]
    },
    "TABIQUE INTERIOR": {
        "category": "Wall",
        "layers": [
            ("Placa de yeso laminado", 0.013, 0.250),
            ("Placa de yeso laminado", 0.013, 0.250),
            ("MW Lana mineral", 0.04, 0.041),
            ("Placa de yeso laminado", 0.013, 0.250),
            ("Placa de yeso laminado", 0.013, 0.250)
        ]
    },
    "FORJADO INTERIOR (ACOND-ACOND)": {
        "category": "Floor",
        "layers": [
            ("Plaqueta de gres", 0.01, 2.300),
            ("Mortero de cemento", 0.05, 0.550),
            ("Mortero de cemento de difusión", 0.065, 0.550),
            ("XPS Expandido", 0.06, 0.034),
            ("FU entrevigado cerámico", 0.25, 0.908),
            ("Cámara de aire sin ventilar horizontal", 0.05, 0.160),
            ("Placa de yeso laminado", 0.015, 0.250)
        ]
    },
    "FORJADO INTERIOR (ACOND-NO HAB)": {
        "category": "Floor",
        "layers": [
            ("Plaqueta de gres", 0.01, 2.300),
            ("Mortero de cemento", 0.055, 0.550),
            ("XPS Expandido", 0.12, 0.034),
            ("FU entrevigado cerámico", 0.25, 0.908),
            ("Cámara de aire sin ventilar horizontal", 0.05, 0.160),
            ("Placa de yeso laminado", 0.015, 0.250)
        ]
    },
    "FORJADO CON CÁMARA SANITARIA": {
        "category": "Floor",
        "layers": [
            ("Plaqueta de gres", 0.01, 2.300),
            ("Mortero de cemento", 0.025, 0.550),
            ("Mortero de cemento de difusión", 0.06, 0.550),
            ("XPS Expandido", 0.10, 0.034),
            ("Forjado Entrevigado EPS mecanizado", 0.30, 0.256),
            ("Lámina de cloruro de polivinilo (PVC)", 0.005, 0.170)
        ]
    },
    "SOLERA DE CÁMARA SANITARIA": {
        "category": "Floor",
        "layers": [
            ("Hormigón en masa", 0.08, 1.650),
            ("Lámina PVC", 0.003, 0.170),
            ("Arena y grava", 0.12, 2.000)
        ]
    },
    "CUBIERTA INCLINADA DE TEJA": {
        "category": "Roof",
        "layers": [
            ("Teja de arcilla cocida", 0.015, 1.000),
            ("Cámara aire ventilada, flujo ascend.", 0.05, 0.060),
            ("XPS Expandido", 0.16, 0.034),
            ("Betún fieltro o lámina", 0.01, 0.230),
            ("Forjado Entrevigado EPS mecanizado", 0.25, 0.266),
            ("Placa de yeso laminado", 0.015, 0.250)
        ]
    }
}


# ========================================================
# HELPER FUNCTIONS
# ========================================================
def m2ft(meters):
    return meters * 3.28084


def ensure_thermal_asset(doc, mat_element, k_val_si):
    """Creates or updates Thermal Asset."""
    therm_id = mat_element.ThermalAssetId
    if therm_id != ElementId.InvalidElementId: return

    try:
        asset_name = "Thermal_" + mat_element.Name
        t_asset = ThermalAsset(asset_name, ThermalMaterialType.Solid)
        # Convert W/mK -> W/ftK (0.3048)
        val_internal = k_val_si * 0.3048
        t_asset.ThermalConductivity = val_internal

        pse = PropertySetElement.Create(doc, t_asset)
        mat_element.ThermalAssetId = pse.Id
    except Exception as e:
        print(f"Warning: Thermal set failed for {mat_element.Name}: {e}")


def get_or_create_material(doc, mat_name, k_val):
    col = FilteredElementCollector(doc).OfClass(Material)
    found_mat = None
    for m in col:
        if m.Name == mat_name:
            found_mat = m
            break

    if not found_mat:
        new_id = Material.Create(doc, mat_name)
        found_mat = doc.GetElement(new_id)

    ensure_thermal_asset(doc, found_mat, k_val)
    return found_mat.Id


def get_template_type(doc, kind):
    # Safe name getter to prevent crashes
    def get_safe_name(elem):
        try:
            p = elem.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
            if p and p.HasValue: return p.AsString()
            return elem.Name
        except:
            return "UNKNOWN"

    col = FilteredElementCollector(doc)
    if kind == 'Wall':
        col.OfClass(WallType)
    elif kind == 'Floor':
        col.OfClass(FloorType)
    elif kind == 'Roof':
        col.OfClass(RoofType)
    col.WhereElementIsElementType()

    elements = list(col.ToElements())
    selected = None

    for t in elements:
        nm = get_safe_name(t)
        if "Generic" in nm or "Genérico" in nm or "Default" in nm:
            selected = t
            break

    if not selected and elements: selected = elements[0]
    return selected


def build_library():
    if not IN_REVIT: return

    TransactionManager.Instance.EnsureInTransaction(doc)
    print("--- 1. VERIFYING MATERIALS ---")

    material_cache = {}
    for type_name, data in PDF_CONSTRUCTIONS.items():
        for layer in data["layers"]:
            mat_name = layer[0]
            k_val = layer[2]
            if mat_name not in material_cache:
                mid = get_or_create_material(doc, mat_name, k_val)
                material_cache[mat_name] = mid
    print("Materials OK.")

    print("\n--- 2. BUILDING TYPES ---")

    wall_tmpl = get_template_type(doc, 'Wall')
    floor_tmpl = get_template_type(doc, 'Floor')
    roof_tmpl = get_template_type(doc, 'Roof')

    # FIX: Static mapping for FilteredElementCollector
    class_map = {
        'Wall': WallType,
        'Floor': FloorType,
        'Roof': RoofType
    }

    for type_name, data in PDF_CONSTRUCTIONS.items():
        kind = data["category"]
        tmpl = None
        if kind == 'Wall':
            tmpl = wall_tmpl
        elif kind == 'Floor':
            tmpl = floor_tmpl
        elif kind == 'Roof':
            tmpl = roof_tmpl

        if not tmpl:
            print(f"Skipping {type_name} (No Template)")
            continue

        # FIX: Use static class instead of tmpl.GetType()
        target_class = class_map.get(kind)

        # Check Exists
        target_type = None
        col = FilteredElementCollector(doc).OfClass(target_class).WhereElementIsElementType()

        # Iterating safely
        for t in col:
            # Safe Name Check
            t_name = "UNKNOWN"
            try:
                t_name = t.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM).AsString()
            except:
                try:
                    t_name = t.Name
                except:
                    pass

            if t_name == type_name:
                target_type = t
                break

        if not target_type:
            try:
                target_type = tmpl.Duplicate(type_name)
                print(f"CREATED: {type_name}")
            except Exception as e:
                print(f"FAIL Duplicate {type_name}: {e}")
                continue
        else:
            print(f"EXISTS: {type_name}")

        # Build Structure
        try:
            cs = target_type.GetCompoundStructure()
            if not cs:
                cs = CompoundStructure.CreateSingleLayerCompoundStructure(
                    MaterialFunctionAssignment.Structure, 0.1, ElementId.InvalidElementId)

            layers_obj = []
            for layer_def in data["layers"]:
                mat_name = layer_def[0]
                width_ft = m2ft(layer_def[1])
                mat_id = material_cache.get(mat_name, ElementId.InvalidElementId)

                new_layer = CompoundStructureLayer(width_ft, MaterialFunctionAssignment.Structure, mat_id)
                layers_obj.append(new_layer)

            cs.SetLayers(layers_obj)
            target_type.SetCompoundStructure(cs)
        except Exception as e:
            print(f"Error setting layers for {type_name}: {e}")

    TransactionManager.Instance.TransactionTaskDone()
    print("\n--- FINAL VERIFICATION ---")
    print("Checking Database for created types:")

    # Final Verification
    missing = []
    for type_name, data in PDF_CONSTRUCTIONS.items():
        kind = data["category"]
        target_class = class_map.get(kind)
        found = False
        for t in FilteredElementCollector(doc).OfClass(target_class).WhereElementIsElementType():
            try:
                nm = t.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM).AsString()
                if nm == type_name:
                    found = True
                    break
            except:
                pass
        if found:
            print(f" [OK] {type_name}")
        else:
            print(f" [MISSING] {type_name}")
            missing.append(type_name)

    if not missing:
        print("\nSUCCESS: All types created successfully.")
    else:
        print("\nWARNING: Some types are missing.")


build_library()