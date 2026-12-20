"""Render the pulled-back 1D histogram as evidence that the remote run
produced real, plottable results."""
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

BASE = os.path.dirname(os.path.abspath(__file__))
CSV = os.path.join(BASE, "output", "transport",
                   "rad4space_h1_Central_Si_Detector_vol_q1.csv")

data = []
with open(CSV, encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("entries"):
            continue
        data.append([float(x) for x in line.split(",")])

sw = [r[1] for r in data]
# 100 real bins sit between one underflow and one overflow row.
bins = sw[1:-1]
x = np.logspace(np.log10(0.001), np.log10(10), len(bins) + 1)

fig, ax = plt.subplots(figsize=(7, 4))
ax.stairs(bins, x, fill=True, color="#0078d4", alpha=0.6)
ax.set_xscale("log")
ax.set_xlabel("Energy [MeV]")
ax.set_ylabel("Entries (sum of weights)")
ax.set_title("Central Si Detector q1  -  remote SLURM run, scp back")
ax.grid(True, which="both", alpha=0.3)
fig.tight_layout()
out = os.path.join(BASE, "result_spectrum.png")
fig.savefig(out, dpi=130)
print("saved", out)
