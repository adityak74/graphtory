# arXiv packages

arXiv does not take Typst, so `build.sh` converts `../main.typ` and `../main-lab.typ`
to LaTeX and packs an upload tarball for each.

```sh
paper/arxiv/build.sh          # both -> out/graphtory-main.tar.gz, out/graphtory-lab.tar.gz
paper/arxiv/build.sh lab      # one version (main | lab)
```

Needs python3 (stdlib only), pandoc >= 3.1 (Typst reader), typst, latexmk/pdflatex/bibtex,
pdftotext. Nothing is downloaded.

## How it works

- `convert.py` reads the `arkheion.with(...)` block (title, authors, abstract, keywords, date),
  renders figures drawn in Typst code (the overview figure) to PDF with `typst compile`,
  runs `pandoc -f typst -t latex` with `filter.lua`, and writes `main.tex` with
  `\documentclass{article}` and standard packages only.
- `filter.lua` attaches `<label>`s to their heading/figure/table, prints references the
  way Typst does (`Section~\ref{..}`, `Figure~\ref{..}`, `Table~\ref{..}`), turns citations
  into `\cite`, makes image paths relative, and fixes a few pandoc quirks (quoted text in
  math, carets, trailing punctuation in bare URLs).
- The bibliography uses `IEEEtran` (Typst's `ieee` style). The shipped `.bib` copy
  double-braces titles to keep their case, as Typst does, and wraps bare URLs in `\url`.
- `build.sh` compiles with latexmk/pdflatex (as arXiv does), fails on undefined
  references or citations, and ships `main.tex`, `main.bbl`, `references.bib`, `figures/`.
- `compare.py` diffs the words of the Typst PDF and the LaTeX PDF
  (`out/compare-*.txt`). The word-count section is the reliable signal. The run lists
  are mostly table cells that pdftotext reads in a different order.

## Known differences from the Typst PDF

- Layout: LaTeX article (11pt, 1in margins) rather than arkheion. Table captions are
  above tables, not below. The related-work table is set at normal size, not 8.5pt.
- Bibliography: IEEEtran lists more authors before "et al." than Typst's CSL style, and
  also prints `howpublished`/`note` fields (arXiv ids, URLs, "Accessed 2026") that Typst
  leaves out. The heading is "References", not "Bibliography".
- Inherited from the Typst source and kept as-is: `main.typ` says "Table Table 2" and
  "Table Table 3" (source writes `Table @battery`). `main-lab.typ` hard-codes
  "Section 2.2" and "Section 2.7" in the related-work table, but in that version those
  sections are 3.2 and 3.7.
