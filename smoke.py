"""Controlled converter test. No real mission is claimed by this fixture."""
import json
from pathlib import Path
import numpy as np
from PIL import Image
import export_scene as ex

def make(folder):
    folder.mkdir(parents=True, exist_ok=True)
    pose = np.eye(4)
    pose[3,:3] = (4.5, -6, 1.25)
    poses = [pose.flatten().tolist()]
    pose[:3,:3] = [[0, 1.2, 0], [-2, 0, 0], [0, 0, 1]]
    pose[3,:3] = (-3.125, 2.25, -1)
    poses.append(pose.flatten().tolist())
    units = [dict(meshes=1, hash="0x0ece3110ecf9d1a8", pose=m) for m in poses]
    # Check the saved light, including the default rotation on the UE light root.
    sun = np.eye(4)
    sun[3,:3] = (0, -800, 600)
    ray = np.eye(4)
    ray[1:3,1:3] = [[.8,-.6],[.6,.8]]
    units.extend([dict(id=3, meshes=0, hash="0x6c86c7947576caf8", level=0, pose=ray.ravel().tolist()),
                  dict(id=4, meshes=0, hash="0xe6beed40eb8deb78", level=0, pose=sun.ravel().tolist())])
    ex.write(folder/"scene.json", dict(version=1, build="25480438", world_count=len(units), units=units,
                                      camera=poses[0], terrain=True, test_only=True))
    ex.write(folder/"terrain.json", dict(width=128,height=128,material_width=128,material_height=128,
                                        zone_width=32,zone_height=32,scatter_count=1,scatter_complete=True))
    x, y = np.indices((128,128))
    (x*4 + y*3 + 32300).astype("<u2").tofile(folder/"height.u16")
    np.zeros((32,32), dtype="<u4").tofile(folder/"zone.u32")
    ((2<<26) + (10<<21) + (5<<16) + (x<<8) + y).astype("<u4").tofile(folder/"material.u32")
    np.array([(0x152f9025913e61ba,(3,1,2,.75,0,0,1,0,1,0,0,0))],dtype=ex.SCATTER).tofile(folder/"scatter.bin")
    maps={}
    for i in (2,10,5):
        path = folder/f"test_{i}.png"
        Image.new("RGB",(16,16),(i*20,160,130)).save(path)
        maps[str(i)]=dict(albedo=str(path),tiling=0.25,verified=False)
    ex.write(folder/"terrain_materials.json",maps)

if __name__=="__main__":
    root = Path(__file__).resolve().parent/".cache"/"fixture"
    make(root)
    print(json.dumps(ex.run(root, True),indent=2))
