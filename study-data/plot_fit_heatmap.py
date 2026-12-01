"""Draws the fit heatmap in the paper (Figure 3).
Usage, from the repository root:
  python3 study-data/plot_fit_heatmap.py study-data/ratings.csv paper/figures/fit_heatmap.pdf
Requires matplotlib."""
import csv,statistics as st,sys
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
rows=list(csv.DictReader(open(sys.argv[1])))
qs=[("fit_overall","Overall needs"),("fit_energy_soreness","Energy & soreness"),("fit_preferences","Preferences"),("fit_weather","Weather")]
sc=[("real","Real"),("rough","Rough"),("average","Average"),("great","Great")]
M=[[st.mean(float(r[q]) for r in rows if r['scenario']==s and r[q] not in('','NA')) for s,_ in sc] for q,_ in qs]
plt.rcParams.update({"font.size":8,"font.family":"DejaVu Sans"})
fig,ax=plt.subplots(figsize=(3.3,2.5))
im=ax.pcolormesh(range(5),range(5),M,cmap="Blues",vmin=3.8,vmax=5.0,edgecolors="white",linewidth=2.5); ax.invert_yaxis()
for i in range(4):
    for j in range(4):
        v=M[i][j]; ax.text(j+0.5,i+0.5,f"{v:.1f}",ha="center",va="center",fontsize=9,color="white" if v>4.55 else "#1a1a1a")
ax.set_xticks([x+0.5 for x in range(4)]); ax.set_xticklabels([l for _,l in sc],fontsize=8); ax.set_yticks([y+0.5 for y in range(4)]); ax.set_yticklabels(["Overall","Energy & soreness","Preferences","Weather"])
ax.set_xlabel("Scenario",labelpad=6); ax.tick_params(axis="x",pad=4); ax.tick_params(axis="y",pad=4); ax.tick_params(length=0)
for sp in ax.spines.values(): sp.set_visible(False)
fig.tight_layout(); fig.savefig(sys.argv[2],bbox_inches="tight"); fig.savefig(sys.argv[2].replace('.pdf','.png'),dpi=200,bbox_inches="tight")
for (q,l),r in zip(qs,M): print(l,[round(x,2) for x in r])
