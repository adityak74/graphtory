#!/usr/bin/env bash
# Build arXiv upload tarballs from the Typst sources.
#   paper/arxiv/build.sh            -> out/graphtory-main.tar.gz, out/graphtory-lab.tar.gz
#   paper/arxiv/build.sh main       -> only one version (main | lab)
# Needs: python3, pandoc (>= 3.1, typst reader), typst, latexmk + pdflatex + bibtex,
# pdftotext (for the text comparison).
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p out

if [ $# -eq 0 ]; then versions=(main lab); else versions=("$@"); fi

for v in "${versions[@]}"; do
  case "$v" in
    main) src=../main.typ ;;
    lab)  src=../main-lab.typ ;;
    *) echo "unknown version $v" >&2; exit 2 ;;
  esac
  dir="out/graphtory-$v"
  python3 convert.py "$src" "$dir"

  # Compile like arXiv does (pdflatex), producing main.bbl to ship.
  (cd "$dir" && latexmk -pdf -interaction=nonstopmode -halt-on-error main.tex >/dev/null 2>&1) \
    || { echo "LaTeX failed, see $dir/main.log" >&2; exit 1; }
  grep -E "undefined|Citation .* undefined|multiply defined" "$dir/main.log" && {
    echo "unresolved references in $v" >&2; exit 1; } || true

  # Text comparison against the Typst PDF.
  typst compile "$src" "out/typst-$v.pdf"
  python3 compare.py "out/typst-$v.pdf" "$dir/main.pdf" > "out/compare-$v.txt" || true

  # Package: sources + .bbl only (no build products, no PDF).
  # (no macOS xattrs/AppleDouble files: arXiv would see them as junk files)
  (cd "$dir" && COPYFILE_DISABLE=1 tar --no-xattrs --no-mac-metadata \
      -czf "../graphtory-$v.tar.gz" main.tex main.bbl *.bib figures)
  cp "$dir/main.pdf" "out/graphtory-$v-latex.pdf"
  echo "built out/graphtory-$v.tar.gz ($(du -h "out/graphtory-$v.tar.gz" | cut -f1))"
done
