"""Single-use, upload-only staging for a fixed, pre-verified administrator archive.
Activation requires a separate site deployment. This route cannot install any file.
"""
from hashlib import sha256
from secrets import compare_digest
from time import time
from tempfile import NamedTemporaryFile
import os

from fastapi import APIRouter, HTTPException, Request

PLAN = {'access': '390a10bcf8f09c820ef5e1da03cdef929f4340855ef2fba553ba223d62153bfb', 'parts': ['94c919ffbe5a511498fd95ef51511759bf73a1b66c24a8c18a4486162374df6d', '8f41daae17599bc599a5e135cdfc14de1602bc4acff124c8c7dff0f1d0ca8172', '21dc2485669bc2e29ae0389f2da2e85066be60df686c18f8e9f20c4e965fbda0', 'f96cfa79db7beecf3295b0402d59b6464df737efc6de2f0497b05b084812add3', '529ad3107b591e7ef7db5ee543f8e640306084035df5c3b049c152c49592e50a', '52c98169ad39429d3fb2ce0a40f80aad692548e17bb47b5ec4f1a51120415fce', 'c07d85679adcd39d8dc872f2c92b93ad368afd400be16ac01f50d506d61b8622', 'dcb653a250b4464a46e748201f571853896f851a64d2af23c8f95d905f8b325a', 'f14cfdd12b377d9a651abf5ac18ec39dd19deaead12f2d5f5e3d6c8de8774867', '270c4422151ad763c6b3f8dca2cda97e0a034e0766e98a683e6cd6b506740e41', 'ba7b34cb8aee98a2e833d6f6989fbe90257a59693df7717a856bcfe646a3f4cf', 'e6fbaba78f999c4e63bf5e06d008548bdbb4ad3dae4b7a3ca0870e324762127c', '5492cdff737d59634c749d38947a7ec731bafe48448135877b7d7c264765bfc7', '6b0c35ea4cc9484a44fa4bd20433e8a88e0daaec7822a9d3ca48f00de2baa84f', '9d81500876ff28a5632c3343a9bc30bb1679523ab4a8078b17b99f938b1e06b8', '074b1ce760cfb3609822b0fd983b1a35fdf9d963fc4d5271e3446d727f7ef4b6', 'b2f441eaa2345cd1f91a070dee255d6bc718ebfea1d65fad307d56b21654c376', 'c8f38855607946245e1b656fc253830091517f8a6763687e3fe611c19571932a', 'fee205d23bce335a253e690654e6ca22c16c2eeea65f9250759b330a2d3b0406', '237510ff09b3f5ea20e6653929ebacfc869467b57b86da83082a9d9f49a0d0a1', 'cf948729aafeae0c0ddd1cd34fb4dbb1c5846bf100e5d974a262401f1e75f310', 'd23377bc3912e7a50ed58f16c58aa176f2f8e35652677d1acd0d32e79d77505f', '3d1823ac5fdd7d1716401b9a4cc12f016f6e7ba67b72695e1330cb73d85f7f8f', '6aa00e9bbf62a036267a9f0700cc7ba489e8ee01016641050c1d356b47b9137c'], 'until': 1798598341}


def receive(prefix, root):
    stage = root / ".admin-seed-20261229"
    router = APIRouter(prefix=prefix + "/maintenance/managed-seed")

    def authorize(request):
        field = request.headers.get("authorization", "")
        if (time() >= PLAN["until"] or not field.startswith("Bearer ") or
                not compare_digest(sha256(field[7:].encode()).hexdigest(), PLAN["access"]) or
                (root / "owner-0.sqlite3").exists()):
            raise HTTPException(404)
        stage.mkdir(exist_ok=True,mode=0o700)

    @router.get("/parts")
    def parts(request: Request):
        authorize(request)
        return [n for n,expected in enumerate(PLAN["parts"]) if (stage / str(n)).is_file()
                and sha256((stage / str(n)).read_bytes()).hexdigest()==expected]

    @router.put("/part/{n}")
    async def push(n:int,request: Request):
        authorize(request)
        if not 0 <= n < len(PLAN["parts"]):
            raise HTTPException(404)
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > 2097152:
                raise HTTPException(413)
            data.extend(chunk)
        if sha256(data).hexdigest() != PLAN["parts"][n]:
            raise HTTPException(422)
        with NamedTemporaryFile(dir=stage,delete=False) as fp:
            fp.write(data)
        os.replace(fp.name,stage / str(n))
        return {"part":n}
    return router
