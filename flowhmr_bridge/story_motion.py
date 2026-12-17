"""Prepare a saved FlowHMR job for the standalone storyboard renderer."""
import json
from pathlib import Path
import sys


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def prepare(root, job, out):
    sys.path.insert(0, str(root))
    from flowhmr.utils.runtime_pmx_motion import pmx_motion
    directory = root / "output/web_jobs" / job
    info = read(directory / "mesh/inspection.json")
    ref = info["body_reference"]
    if ref not in ("neutral", "male", "female"):
        raise ValueError("Unsupported body reference")
    library = root / "models/characters"
    catalog = read(library / ".preview.json")
    actor = catalog.get("actors", {}).get(job)
    saved = actor if actor is not None else catalog["defaults"]["single"]
    identifier = saved["id"]
    if not identifier or not all(c in "0123456789abcdef" for c in identifier):
        raise ValueError("No saved FBX character")
    files = library / identifier / "files"
    model = next(f for f in files.rglob("*") if f.suffix.lower()==".fbx")
    offsets = saved.get("poses", {}).get(identifier) if actor is not None else saved.get("offsets")
    floor = (read(directory/"job.json").get("correction") or {}).get("floor_m",info["ground"]["height_m"])
    data,meta = pmx_motion(directory,root/"models/body_models/smplh"/ref/"model.npz",
                           directory/"mesh/joints.bin",info,floor)
    (out/"motion.bin").write_bytes(data)
    assets = [model]+[p for p in files.rglob("*") if p.suffix.lower() in (".jpg",".png",".jpeg",".tga",".bmp")]
    config = dict(meta=meta, offsets=offsets, files=[[p.name,p.as_uri()] for p in assets])
    (out/"source.json").write_text(json.dumps(config),encoding="utf-8")


if __name__ == "__main__":
    prepare(Path(sys.argv[1]),sys.argv[2],Path(sys.argv[3]))
