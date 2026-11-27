"""Word-level diff of two PDFs' text (Typst original vs LaTeX build).

usage: python3 compare.py typst.pdf latex.pdf
Prints every run of words present in one PDF but not the other (n-gram based,
so moved floats do not count); exit 1 if any run is longer than 3 words.
"""
import re
import subprocess
import sys


def words(pdf):
    t = subprocess.run(["pdftotext", "-nopgbrk", pdf, "-"], check=True,
                       capture_output=True, text=True).stdout
    t = t.replace("-\n", "").replace("-", "")  # host-run == hostrun == host-\nrun
    # body only: cut at the last References/Bibliography heading
    cut = max(t.rfind("\nReferences\n"), t.rfind("\nBibliography\n"))
    if cut > 0:
        t = t[:cut]
    t = t.replace("ﬁ", "fi").replace("ﬂ", "fl").replace("ﬀ", "ff")
    t = re.sub(r"[‘’]", "'", t)
    t = re.sub(r"[“”]", '"', t)
    return [w for w in re.split(r"[^\w']+", t.lower()) if w]


def missing(src, dst, n=4):
    """Runs of words in src whose surrounding n-grams never occur in dst.
    Order-independent, so floats that moved do not count as differences."""
    grams = {tuple(dst[i:i + n]) for i in range(len(dst) - n + 1)}
    hit = [False] * len(src)
    for i in range(len(src) - n + 1):
        if tuple(src[i:i + n]) in grams:
            for k in range(i, i + n):
                hit[k] = True
    runs, i = [], 0
    while i < len(src):
        if hit[i]:
            i += 1
            continue
        j = i
        while j < len(src) and not hit[j]:
            j += 1
        runs.append((i, " ".join(src[i:j])))
        i = j
    return runs


def main(a, b):
    wa, wb = words(a), words(b)
    big = 0
    for name, src, dst in (("only in typst", wa, wb), ("only in latex", wb, wa)):
        print(f"== {name} ==")
        for i, run in missing(src, dst):
            print(f"  @{i}: {run}")
            big += len(run.split()) > 3
    from collections import Counter
    ca, cb = Counter(wa), Counter(wb)
    print("== word count differences (order-free; catches dropped table cells) ==")
    print("  typst-only:", dict((ca - cb).most_common()))
    print("  latex-only:", dict((cb - ca).most_common()))
    print(f"words typst={len(wa)} latex={len(wb)} runs_over_3_words={big}")
    return 1 if big else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
