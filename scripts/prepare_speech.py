"""Build GPU-friendly copies of two pinned ONNX graphs without a new download.

Undo the dynamic activation quantizer around each constant-weight integer
product. Keep residual paths and normalization at float32. Re-express the
dequantized weights at float16 precision in an external file. This cannot
recover information lost by the original quantization. Only the exact two
model revisions in the lockfile are accepted.
"""

import os
import shutil
import tarfile
import tempfile
from collections import defaultdict
from pathlib import Path
import time
import sys
import onnx
from onnx import TensorProto as T, helper as h, numpy_helper as nh
from onnx.external_data_helper import set_external_data

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from localdub.common import ROOT, MODELS, atomic, read, sha
from localdub.speech_backend import LIB, LIBRARIES, GRAPHS, OUTPUTS, matches


def prepare(src, dest):
    t = time.monotonic()
    graph = onnx.load(src)
    g = graph.graph
    by_out = {y: n for n in g.node for y in n.output}
    by_in = defaultdict(list)
    for n in g.node:
        for x in n.input:
            by_in[x].append(n)
    init = {v.name: v for v in g.initializer}
    print("loaded", src, round(time.monotonic() - t, 2))
    nodes = []
    changed = set()
    path = dest.with_suffix(".data")
    with path.open("wb") as blob:
        for i, n in enumerate(g.node):
            if n.op_type not in ("MatMulInteger", "ConvInteger"):
                nodes.append(n)
                continue
            a, b, za, zb = n.input
            quant = by_out[a]
            assert quant.op_type == "DynamicQuantizeLinear" and list(quant.output)[::2] == [a, za]
            (cast,) = by_in[n.output[0]]
            (mul,) = by_in[cast.output[0]]
            assert cast.op_type == "Cast" and mul.op_type == "Mul"
            prod = by_out[next(x for x in mul.input if x != cast.output[0])]
            assert prod.op_type == "Mul" and quant.output[1] in prod.input
            scale = next(x for x in prod.input if x != quant.output[1])
            assert scale in init and b in init and zb in init
            if b not in changed:
                tensor = init[b]
                w = nh.to_array(tensor)
                factor, zero = nh.to_array(init[scale]), nh.to_array(init[zb])
                assert factor.size == zero.size == 1
                flat = ((w.astype("float32") - zero.item()) * factor.item()).astype("<f2")
                blob.write(b"\0" * (-blob.tell() % 4096))
                offset = blob.tell()
                blob.write(memoryview(flat).cast("B"))
                set_external_data(tensor, location=path.name, offset=offset, length=flat.nbytes)
                tensor.ClearField("raw_data")
                tensor.data_type = T.FLOAT16
                changed.add(b)
            key = f"half{i}_"
            op = h.make_node(n.op_type[:-7], [key + "x", b], [key + "y"], name=key + "product")
            op.attribute.extend(n.attribute)
            nodes.extend(
                [
                    h.make_node(
                        "Cast", [quant.input[0]], [key + "x"], to=T.FLOAT16, name=key + "input"
                    ),
                    op,
                    h.make_node(
                        "Cast", [key + "y"], list(mul.output), to=T.FLOAT, name=key + "output"
                    ),
                ]
            )
    keep = set(x.name for x in g.output)
    # Skip original Mul nodes before reverse liveness, as their outputs are reused by new Cast.
    replaced = {
        n.output[0] for n in nodes if n.name.startswith("half") and n.name.endswith("_output")
    }
    active = []
    for n in reversed(nodes):
        if n.op_type == "Mul" and n.output[0] in replaced:
            continue
        if any(x in keep for x in n.output):
            keep.update(n.input)
            active.append(n)
    assert all(
        n.op_type not in ("DynamicQuantizeLinear", "MatMulInteger", "ConvInteger") for n in active
    )
    del g.node[:]
    g.node.extend(reversed(active))
    for fields in [g.initializer, g.value_info]:
        for i in reversed(range(len(fields))):
            if fields[i].name not in keep:
                del fields[i]
    print(
        "changed",
        len(changed),
        "ops",
        len(g.node),
        "initializers",
        len(g.initializer),
        round(time.monotonic() - t, 2),
    )
    onnx.save(graph, str(dest))
    onnx.checker.check_model(str(dest))
    print("saved", dest, round(time.monotonic() - t, 2))


def extract_runtime(archive):
    LIB.mkdir(exist_ok=True, parents=True)
    if matches(LIB, LIBRARIES, full=True):
        return
    with tarfile.open(archive, "r|bz2") as src:
        for m in src:
            name = Path(m.name).name
            if name not in LIBRARIES or not m.isfile() or Path(m.name).parent.name != "lib":
                continue
            with src.extractfile(m) as f, atomic(LIB / name) as tmp:
                with tmp.open("wb") as output:
                    shutil.copyfileobj(f, output, 1024 * 1024)
                if sha(tmp) != LIBRARIES[name][1]:
                    raise RuntimeError("语音运行库校验未通过 " + name)
    if not matches(LIB, LIBRARIES):
        raise RuntimeError("压缩包中未找到完整的语音 GPU 运行库。")


def main():
    from localdub.offline import local_environment, deny_ip

    local_environment()
    deny_ip()
    assets = read(ROOT / "assets.lock.json")
    archive = next(e for e in assets if e["group"] == "asr-gpu")
    if sha(ROOT / archive["path"]) != archive["sha256"]:
        raise RuntimeError("GPU 语音压缩包校验未通过。")
    extract_runtime(ROOT / archive["path"])
    GRAPHS.mkdir(exist_ok=True, parents=True)
    for source, base in [("parakeet/encoder.int8.onnx", "enc"), ("qc/model.int8.onnx", "qc")]:
        files = {k: v for k, v in OUTPUTS.items() if k.startswith(base + ".")}
        if matches(GRAPHS, files, full=True):
            print("已校验", base, flush=True)
            continue
        dest = MODELS / source
        locked = next(e["sha256"] for e in assets if ROOT / e["path"] == dest)
        if sha(dest) != locked:
            raise RuntimeError("源文件校验未通过 " + source)
        # A separate working directory permits an interrupted rebuild.
        with tempfile.TemporaryDirectory(dir=GRAPHS) as folder:
            work = Path(folder)
            prepare(dest, work / (base + ".onnx"))
            if not matches(work, files, full=True):
                raise RuntimeError("混合精度模型校验未通过 " + source)
            for suffix in (".data", ".onnx"):
                os.replace(work / (base + suffix), GRAPHS / (base + suffix))
    print("CUDA 语音模型准备完毕。")


if __name__ == "__main__":
    main()
