"""Complete the upper-tier INV family using the six strength models."""
from pathlib import Path
import hashlib
import re
import shutil


RELATIVE = Path("platforms/nangate45_3D/lib_upper")
ACTIVE_NAME = "NangateOpenCellLibrary_typical.upper.lib"
COMPLETE_NAME = "NangateOpenCellLibrary_typical.upper copy.lib"
EXPECTED = {f"INV_X{n}_upper" for n in (1,2,4,8,16,32)}


def artifact(path):
    path = Path(path).resolve(strict=True)
    data = path.read_bytes()
    return {"path":str(path),"sha256":hashlib.sha256(data).hexdigest(),"bytes":len(data)}


def validate_restore(active, complete):
    active, complete = Path(active),Path(complete)
    old, new = active.read_bytes(),complete.read_bytes()
    difference = len(new)-len(old)
    if difference <= 0:
        raise RuntimeError("Complete Liberty must add the missing models")
    prefix = next((i for i,(a,b) in enumerate(zip(old,new)) if a!=b),min(len(old),len(new)))
    if new[:prefix]+new[prefix+difference:] != old:
        raise RuntimeError("Reference changes existing Liberty bytes; restoration requires review")
    declaration = rb"(?m)^\s*cell\s*\(\s*([A-Za-z0-9_]+)\s*\)\s*\{"
    old_cells = re.findall(declaration,old)
    new_cells = re.findall(declaration,new)
    inserted = re.findall(declaration,new[prefix:prefix+difference])
    expected = {n.encode() for n in EXPECTED}
    if (set(new_cells)-set(old_cells)!=expected or set(inserted)!=expected
            or len(inserted)!=6 or len(new_cells)!=len(set(new_cells))
            or len(new_cells)!=len(old_cells)+6):
        raise RuntimeError("Complete Liberty does not add exactly the six absent INV models")
    return {"status":"passed","policy":"restore_missing_upper_inverter_models",
            "active_source":artifact(active),"complete_reference":artifact(complete),
            "added_cells":sorted(EXPECTED),"insertion_offset_bytes":prefix,
            "inserted_bytes":difference,"active_cell_count":len(old_cells),
            "complete_cell_count":len(new_cells),"all_existing_bytes_preserved":True,
            "existing_cell_models_units_templates_unchanged":True}


def install_complete_upper(flow, source_flow):
    flow, source_flow = Path(flow),Path(source_flow)
    active, complete = source_flow/RELATIVE/ACTIVE_NAME,source_flow/RELATIVE/COMPLETE_NAME
    proof = validate_restore(active,complete)
    target = flow/RELATIVE/ACTIVE_NAME
    if target.resolve()==active.resolve():
        raise RuntimeError("Only an isolated experiment copy can receive the library restoration")
    if artifact(target)["sha256"] != proof["active_source"]["sha256"]:
        raise RuntimeError("The new flow does not contain the expected original library")
    shutil.copy2(complete,target)
    proof["installed"] = artifact(target)
    if proof["installed"]["sha256"] != proof["complete_reference"]["sha256"]:
        raise RuntimeError("Installed library differs from the verified complete reference")
    return proof


if __name__ == "__main__":
    import argparse
    import json
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--flow",type=Path,required=True)
    args=ap.parse_args()
    print(json.dumps(validate_restore(args.flow/RELATIVE/ACTIVE_NAME,args.flow/RELATIVE/COMPLETE_NAME),indent=2))
