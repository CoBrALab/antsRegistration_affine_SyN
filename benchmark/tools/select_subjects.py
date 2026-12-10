"""Choose the cohort's subjects: at most CAP per dataset, written to benchmark/subjects.tsv.

subjects.tsv is the cohort definition. fetch.sh downloads only those subjects and
`cohort.py manifest` ignores everything else. Regenerate it only deliberately
(`cohort.py select` on a manifest built from a full fetch); the tune/test split and
pair ids depend on it.

Selection, deterministic:
  1. Subjects whose images carry trusted (manual / semi-manual) labels or landmarks.
  2. Round-robin over a per-dataset stratum (site, contrast regime, age, ...) in
     hash order, so the sample spans acquisition diversity.
  3. Split balance: about 60% tune / 40% test (same hash split as pairing.py).
  4. Datasets with images ITK cannot read reserve HEADER_SLOTS of the cap for them.
"""
import csv
import re
from collections import defaultdict
from pathlib import Path

import pairing

CAP = 10
HEADER_SLOTS = 2
# Datasets whose natural unit is larger than CAP subjects but small on disk and with
# manual labels throughout: keep all.
KEEP_ALL = {"m_neat"}


def _site(r):
    m = re.search(r"site=([^;]+)", r["notes"])
    return m[1] if m else ""


def _field(name):
    def f(r):
        m = re.search(rf"{name}=([^;]+)", r["notes"])
        return m[1].strip() if m else ""
    return f


STRATA = {
    "h_ixi": _site,
    "r_standardrat": _site,
    # MultiRat: one subject per contrast x sequence regime (all files are named T2w;
    # the real contrast is in participants.tsv). T1-weighted regimes are taken first.
    # Note: one site lists anat_contrast T3..T11 per subject (metadata glitch) -> T2.
    "r_multirat": lambda r: ("T1:" if _field("anat_contrast")(r) == "T1" else "T2:")
                            + _field("anat_sequence")(r).lower(),
    "r_camri": lambda r: r["spacing"].split("x")[-1],          # 1 mm slices vs 0.2 iso
    "m_camri": lambda r: r["spacing"].split("x")[-1],
    "q_sbri": lambda r: "",
}

# Per-subject requirements (all images of the subject are passed in).
REQUIRE = {
    "h_ixi": lambda rs: {"T1w", "T2w", "PDw"} <= {r["contrast"] for r in rs},
    "m_ben_t2": lambda rs: len({r["session"] for r in rs}) >= 2,       # longitudinal
    "c_bminds_na216": lambda rs: {"invivo", "exvivo"} <= {r["session"] for r in rs}
                      or {"T1w", "T2w"} <= {r["contrast"] for r in rs},
    "h_nimh_hv": lambda rs: {"T1w", "T2w", "FLAIR"} <= {r["contrast"].split("_")[0] for r in rs},
}

# Prefer subjects that have both in vivo and ex vivo (marmoset) before others.
BONUS = {
    "c_bminds_na216": lambda rs: {"invivo", "exvivo"} <= {r["session"] for r in rs},
}


# Extra subjects beyond CAP for fMRI/diffusion -> structural pairs, where none of the
# capped subjects has those series. Brain/MINDS animals with BOTH anesthetized rest
# fMRI (invivo/i_fMRI_Aneth_raw) and DWI (invivo/i_DWI), listed 2026-11-20.
FUNC_DWI_EXTRA = {
    "c_bminds_na216": (5, ["i" + x for x in (
        "005", "006", "007", "008", "009", "010", "013", "014", "015", "017", "028", "029",
        "034", "036", "042", "043", "045", "060", "064", "069", "092", "122", "152", "155",
        "156", "165", "166")]),
    # SBRI: only these three animals have rest BOLD in the PRIME-DE tarball.
    "q_sbri": (3, ["032309", "032310", "032311"]),
}


def _extras():
    rows = []
    for ds, (n, ids) in FUNC_DWI_EXTRA.items():
        subs = sorted(ids, key=lambda s: pairing._h("sel", ds, s))
        if n >= len(subs):  # take all
            rows += [(ds, s, "fMRI/DWI -> structural (beyond cap)") for s in subs]
            continue
        want = {"tune": round(n * 0.6), "test": n - round(n * 0.6)}
        for s in subs:
            sp = pairing.split_of(ds, s)
            if want[sp] > 0:
                want[sp] -= 1
                rows.append((ds, s, "fMRI/DWI -> structural (beyond cap)"))
    return rows


def select(data_dir, out_path):
    with open(Path(data_dir) / "images.tsv") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    imgs = defaultdict(lambda: defaultdict(list))
    trusted = set()
    for r in rows:
        if r["is_template"] == "yes":
            continue
        if r["role"] == "image":
            imgs[r["dataset_id"]][r["subject"]].append(r)
        elif r["gt_provenance"] in pairing.TRUSTED and r["role"] in ("labels", "landmarks"):
            trusted.add((r["dataset_id"], r["subject"]))

    chosen = []
    for ds, subs in sorted(imgs.items()):
        if ds in KEEP_ALL or len(subs) <= CAP:
            chosen += [(ds, s, "all subjects kept") for s in sorted(subs)]
            continue
        req = REQUIRE.get(ds, lambda rs: True)
        strat = STRATA.get(ds, lambda r: "")
        bonus = BONUS.get(ds, lambda rs: False)
        readable = {s: rs for s, rs in subs.items()
                    if req(rs) and all(r["itk_readable"] == "yes" for r in rs)}
        unreadable = sorted((s for s, rs in subs.items()
                             if any(r["itk_readable"] != "yes" for r in rs)),
                            key=lambda s: pairing._h("sel", ds, s))
        picks = [(s, "header stress: ITK cannot read") for s in unreadable[:HEADER_SLOTS]]
        cap = CAP - len(picks)
        want = {"tune": round(cap * 0.6), "test": cap - round(cap * 0.6)}
        have = {"tune": 0, "test": 0}

        def take(s, why):
            sp = pairing.split_of(ds, s)
            if have[sp] >= want[sp] or s in {p for p, _ in picks}:
                return False
            have[sp] += 1
            picks.append((s, why))
            return True

        order = sorted(readable, key=lambda s: (not bonus(readable[s]), pairing._h("sel", ds, s)))
        for s in order:
            if (ds, s) in trusted:
                take(s, "trusted ground truth")
        buckets = defaultdict(list)
        for s in order:
            buckets[strat(readable[s][0])].append(s)
        keys = sorted(buckets, key=lambda k: (not k.startswith("T1:"), pairing._h("stratum", ds, k)))
        while sum(have.values()) < cap and any(buckets.values()):
            for k in keys:
                while buckets[k]:
                    s = buckets[k].pop(0)
                    label = strat(readable[s][0])
                    if take(s, f"stratum {label}" if label else "hash order"):
                        break
        chosen += [(ds, s, why) for s, why in picks]

    chosen_keys = {(d, s) for d, s, _ in chosen}
    chosen += [r for r in _extras() if (r[0], r[1]) not in chosen_keys]
    with open(out_path, "w") as f:
        f.write("dataset_id\tsubject\tsplit\treason\n")
        for ds, s, why in sorted(chosen):
            f.write(f"{ds}\t{s}\t{pairing.split_of(ds, s)}\t{why}\n")
    print(f"[select] wrote {out_path} ({len(chosen)} subjects)")


def load(path):
    try:
        with open(path) as f:
            return {(r["dataset_id"], r["subject"]) for r in csv.DictReader(f, delimiter="\t")}
    except FileNotFoundError:
        return None
