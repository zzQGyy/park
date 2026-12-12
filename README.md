# LoopPoint dual-hart SPLASH-2 checkpoints

This repository contains **checkpoint images, their W counter snapshots, and
one matching restorer beside every unique W checkpoint**. Checkpoint and
restorer pairing is explicit in the directory layout; the restorer is a
separate executable passed with `-r`, not embedded in the `.zstd` image.

## Datasets

| Set | Producer mode | Programs | Representatives | Unique W images | Known endpoint blockers |
|---|---|---:|---:|---:|---|
| `dcfg113` | QEMU TCG single | 11 | 113 | 100 | 0 |
| `single135` | QEMU TCG single | 14 | 135 | 121 | `barnes/120` |
| `multi94` | QEMU TCG multi | 14 | 94 | 84 | `radiosity/437`, `502`, `562`, `618` |

All checkpoints are dual-hart. `single` and `multi` refer to how QEMU generated
the checkpoint data, not to the XiangShan target core count. See `catalog/`
for representative weights, W/S/E PC/counts, marker-sidecar hashes, and
blocked endpoint records. Several representatives can share one W image but
have distinct S/E targets and weights.

A checkpoint folder looks like:

```text
datasets/single135/checkpoints/fft/0/
├── checkpoint.zstd
├── checkpoint.zstd.markers.json
└── restorer.bin
```

`checkpoint.zstd.markers.json` is the **W-time counter snapshot**. In
particular, its count for the E PC is the baseline used to know when the
requested E occurrence will be reached. If the PC is absent, its W baseline
is zero. The catalog contains the target S/E PC/count; the sidecar contains
the starting counter baseline.

## Generate the EMU region config

The EMU does **not** take the marker JSON as a direct command-line option.
Generate `region.cfg` from the selected representative in the catalog and
its adjacent W marker sidecar. This reads and hash-checks the `.zstd`,
sidecar, and restorer, then writes `start_pc/count/baseline` and
`end_pc/count/baseline` for the EMU:

```bash
RUN_DIR=$(mktemp -d /tmp/fft-0-diff.XXXXXX)
python3 tools/checkpoints.py \
  --root datasets/single135 \
  --catalog catalog/single135.json \
  --case fft/0 \
  --config-out "$RUN_DIR/region.cfg"
```

For this example, the generated config uses S `0x10ab0/1` and E
`0x12f3c/70149`; E's baseline is taken from `datasets/single135/checkpoints/fft/0/checkpoint.zstd.markers.json` (zero if absent). Select the representative ID in the catalog and use its mapped W image. The representative ID and W checkpoint directory can differ. A checkpoint alone restores W; it does not know which representative's E to stop at.

## Run with XiangShan EMU

From the repository root, set `SPEC_DIR` to the directory containing your
matching dual-core EMU and (for differential mode) dual-core NEMU library:

```bash
SPEC_DIR=/path/to/xiangshan-build
SET_ROOT=datasets/single135
CASE=fft/0
CHECKPOINT="$SET_ROOT/checkpoints/fft/0/checkpoint.zstd"
RESTORER="$SET_ROOT/checkpoints/fft/0/restorer.bin"
CFG="$RUN_DIR/region.cfg"

mkdir -p "$RUN_DIR/dramsim3"
LP_REGION_CONFIG="$CFG" LP_QEMU_CONTROL=keep-timers \
  "$SPEC_DIR/emu-gsim" \
  -i "$CHECKPOINT" -r "$RESTORER" --overwrite-auto=1 \
  --ram-size=512MB \
  --dramsim3-ini=/nfs/home/share/ci-workloads/DRAMsim3/configs/XiangShan.ini \
  --dramsim3-outdir="$RUN_DIR/dramsim3" \
  --diff "$SPEC_DIR/riscv64-nemu-interpreter-so"
```

Do not add fixed `-I`/`-W` limits to define the ROI. The config's S/E PC/count
markers end the measurement. A finite `-C` can be added only as a safety
watchdog; reaching it before E is a failed measurement.

### DUT-only `--no-diff`

DUT-only execution requires the feature branch EMU built with
`FULL_BASIC_DIFF=1` **and a pinned instruction layout for the original
benchmark ELF**. No standalone ELF or opcode layout is mirrored here. You
must use the matching local profile's layout, not another executable's layout.
The config generator checks the supplied layout exists; it does not verify its
ELF provenance. Use the feature branch's ELF/layout binding checks when
preparing that local file.

Generate the no-diff config **before** launching the EMU:

```bash
RUN_DIR=$(mktemp -d /tmp/fft-0-nodiff.XXXXXX)
python3 tools/checkpoints.py \
  --root datasets/single135 --catalog catalog/single135.json --case fft/0 \
  --config-out "$RUN_DIR/region.cfg" --no-diff \
  --instruction-layout /path/to/hash-matching/fft/instruction-layout.tsv

LP_REGION_CONFIG="$RUN_DIR/region.cfg" LP_QEMU_CONTROL=keep-timers \
  "$SPEC_DIR/emu-gsim" -i "$CHECKPOINT" -r "$RESTORER" \
  --overwrite-auto=1 --ram-size=512MB --no-diff
```

The `--no-diff` receipt explicitly reports that differential correctness was
not checked. Pre-instruction privilege is unavailable in that observer, so
filtered effective-work diagnostics are marked incomplete; architectural
instruction/cycle/IPC measurements are separate.

## Validation limitations

The files were generated as dual-hart W checkpoints and their marker snapshots
were hash-verified. A successful restore or E receipt is not a numeric oracle
check, normal program-exit check, or proof of sampled-vs-full performance
accuracy. Use only representatives whose catalog endpoint status is not
blocked. Original SPLASH-2 source notices and terms still apply; this repository
does not grant additional rights to third-party materials.

## Concurrent runs

See **CONCURRENT SINGLE-EMU RUNS WITH INDEPENDENT MARKER CONFIGS** in
[USAGE.txt](USAGE.txt) for a complete FFT + Barnes example. Each process uses
its own `LP_REGION_CONFIG`, fresh output directory, logs and PID. The example
includes config preparation, background launches and separate `wait` results.
These environment variables are per child process, not shared mutable state.
