"""Independently check Paper2Run's NDP evidence ZIP using only the standard library."""

import ast
import csv
import hashlib
import io
import json
import math
import statistics
import struct
import sys
import zipfile
from pathlib import Path


def check(condition, label):
    if not condition:
        raise ValueError(label)


def array(blob):
    check(blob[:6] == b"\x93NUMPY", "NPY magic")
    base = 10 if blob[6] == 1 else 12
    end = base + int.from_bytes(blob[8:base], "little")
    header = ast.literal_eval(blob[base:end].decode("ascii").strip())
    check(header["shape"] == (30,) and not header["fortran_order"], "NPY header")
    dtype = {"<f4": "f", "<f8": "d"}[header["descr"]]
    return struct.unpack("<30" + dtype, blob[end:])


def verify(file):
    with zipfile.ZipFile(file) as pack:
        names = set(pack.namelist())
        check(len(names) == len(pack.infolist()), "duplicate entries")
        check(sum(i.file_size for i in pack.infolist()) < 20_000_000, "too large")
        check("SHA256SUMS.txt" in names, "missing SHA256SUMS.txt")
        manifest = pack.read("SHA256SUMS.txt").decode().splitlines()
        verified = set()
        for line in manifest:
            digest, name = line.split("  ", 1)
            check(name in names, f"missing file: {name}")
            check(name not in verified, f"duplicate checksum: {name}")
            check(hashlib.sha256(pack.read(name)).hexdigest() == digest, name)
            verified.add(name)
        check(verified == names - {"SHA256SUMS.txt"}, "manifest coverage")
        report = json.loads(pack.read("report.json"))
        sheet = list(
            csv.reader(io.StringIO(pack.read("epochs.csv").decode("utf-8-sig")))
        )
        check(len(sheet) == 151, "CSV row count")
        samples = {"default": [], "ten": []}
        for seed in range(5):
            pairs = json.loads(pack.read(f"data/{seed}-paired.json"))["epochs"]
            check(len(pairs) == 30 and pairs == report["records"][seed], "pair records")
            values = array(pack.read(f"data/{seed}-test_mse_history.npy"))
            for i, pair in enumerate(pairs):
                ss, epoch, a, b, idx_a, idx_b = sheet[1 + 30 * seed + i]
                check(
                    (int(ss), int(epoch)) == (seed, i + 1) and pair["epoch"] == i + 1,
                    "order",
                )
                check(
                    float(a) == pair["default"] == values[i]
                    and float(b) == pair["ten"],
                    "MSE",
                )
                check(
                    list(map(int, idx_a.split())) == pair["default_indices"],
                    "default indices",
                )
                picked = list(map(int, idx_b.split()))
                check(
                    picked == pair["ten_indices"]
                    and len(set(picked)) == len(picked) == 10,
                    "10 indices",
                )
            for key, sample in samples.items():
                sample.append(pairs[-1][key])
        print(file.name, report["job"], "150 rows", len(verified), "verified entries")
        for key, numbers in samples.items():
            mean = statistics.mean(numbers)
            sem = statistics.stdev(numbers) / math.sqrt(len(numbers))
            delta = (mean - 0.0209) / 0.0209
            for label, value in (("mean", mean), ("sem", sem), ("relative", delta)):
                check(
                    math.isclose(report[key][label], value, rel_tol=1e-12),
                    key + " " + label,
                )
            print(f"{key}: {mean:.9f} +/- {sem:.9f} ({delta:+.4%})")


if __name__ == "__main__":
    verify(
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else Path(__file__).with_name("evidence.zip")
    )
