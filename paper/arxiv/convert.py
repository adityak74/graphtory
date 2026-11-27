"""Convert paper/<src>.typ (arkheion template) into a LaTeX source tree for arXiv.

usage: python3 convert.py SRC.typ OUTDIR

Handles the Typst subset used by main.typ / main-lab.typ:
  * the `#show: arkheion.with(...)` block -> \\title/\\author/\\date/abstract/keywords
  * `#figure(...)` whose body is Typst code (not image/table) -> rendered to a
    PDF with `typst compile` and included as an image
  * everything else -> `pandoc -f typst -t latex` + filter.lua
  * `#bibliography("x.bib", ...)` -> \\bibliography{x} with IEEEtran (Typst "ieee")
"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MARK = "ZZABSTRACTENDZZ"
TEXTWIDTH = "16.51cm"  # 6.5in, matches geometry margin=1in below


def match_close(s, i):
    """s[i] is an opening ( [ or {; return index of its partner. Skips strings."""
    pairs = {"(": ")", "[": "]", "{": "}"}
    stack, j, in_str = [], i, False
    while j < len(s):
        c = s[j]
        if in_str:
            if c == "\\":
                j += 1
            elif c == '"':
                in_str = False
        elif c == '"' and "]" not in stack:
            in_str = True  # strings only inside code, not inside [markup]
        elif c in pairs:
            stack.append(pairs[c])
        elif stack and c == stack[-1]:
            stack.pop()
            if not stack:
                return j
        j += 1
    raise ValueError(f"unbalanced bracket at {i}")


def arg(block, name):
    """Value text of `name:` inside the arkheion.with(...) block."""
    m = re.search(rf"\b{name}:\s*", block)
    if not m:
        return None
    i = m.end()
    if block[i] in "([{":
        return block[i:match_close(block, i) + 1]
    if block[i] == '"':
        return block[i:block.index('"', i + 1) + 1]
    raise ValueError(name)


def strs(s):
    return re.findall(r'"((?:[^"\\]|\\.)*)"', s or "")


def tex_escape(s):
    rep = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$",
           "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}",
           "^": r"\textasciicircum{}"}
    return "".join(rep.get(c, c) for c in s)


def arxiv_bib(b):
    """Typst's bibliography keeps title case and plain URLs; make BibTeX do the same."""
    b = re.sub(r"^(\s*title\s*=\s*)\{(.*)\}(\s*,?\s*\}?)\s*$", r"\1{{\2}}\3", b, flags=re.M)
    return re.sub(r"=\s*\{(https?://[^{}\s]+)\}", r"= {\\url{\1}}", b)


def render_code_figures(body, out):
    """Replace code-drawn figure bodies with image("figures/<label>.pdf")."""
    pos, n = 0, 0
    while True:
        i = body.find("#figure(", pos)
        if i < 0:
            return body
        op = i + len("#figure")
        cl = match_close(body, op)
        inner = body[op + 1:cl]
        # first positional argument: skip `name: value,` pairs
        k = 0
        while True:
            m = re.match(r"\s*([a-z-]+):\s*", inner[k:])
            if not m:
                break
            k += m.end()
            j = k
            if inner[j] in "([{":
                j = match_close(inner, j) + 1
            else:
                while inner[j] not in ",)":
                    j += 1
            k = j + 1  # skip comma
        m = re.match(r"\s*", inner[k:])
        k += m.end()
        if inner[k] in "{[":
            e = match_close(inner, k)
            code = inner[k:e + 1]
            lab = re.match(r"\s*<([\w-]+)>", body[cl + 1:])
            n += 1
            name = f"{lab.group(1) if lab else 'fig' + str(n)}-typst"
            src = out / f"{name}.typ"
            src.write_text(
                f'#set page(width: {TEXTWIDTH}, height: auto, margin: 0pt)\n'
                '#set text(font: "New Computer Modern")\n'
                f"#{code if code[0] == '{' else code}\n")
            subprocess.run(["typst", "compile", str(src), str(out / "figures" / f"{name}.pdf")],
                           check=True)
            src.unlink()
            inner = inner[:k] + f'image("figures/{name}.pdf", width: 100%)' + inner[e + 1:]
            body = body[:op + 1] + inner + body[cl:]
            cl = op + 1 + len(inner)
        pos = cl


def main(src, out):
    src, out = Path(src).resolve(), Path(out).resolve()
    if out.exists():
        shutil.rmtree(out)
    (out / "figures").mkdir(parents=True)
    text = src.read_text()

    i = text.index("#show: arkheion.with(")
    op = text.index("(", i)
    cl = match_close(text, op)
    meta, body = text[op:cl + 1], text[cl + 1:]

    title = strs(arg(meta, "title"))[0]
    authors_src = arg(meta, "authors")
    authors = [dict(re.findall(r'(\w+):\s*"([^"]*)"', a))
               for a in re.findall(r"\(([^()]*name:[^()]*)\)", authors_src)]
    abstract = arg(meta, "abstract")[1:-1]
    keywords = strs(arg(meta, "keywords"))
    date = strs(arg(meta, "date"))[0] if arg(meta, "date") else ""

    bib = re.search(r'#bibliography\("([^"]+)"[^)]*\)', body)
    bibfile = bib.group(1) if bib else None
    if bib:
        body = body[:bib.start()] + body[bib.end():]
    if re.search(r"^#import", body, re.M):
        sys.exit("unexpected #import in body")

    body = render_code_figures(body, out)
    typ = out / "_input.typ"
    typ.write_text(abstract + f"\n\n{MARK}\n\n" + body)
    tex = subprocess.run(
        ["pandoc", "-f", "typst", "-t", "latex", "--wrap=preserve",
         "--lua-filter", str(HERE / "filter.lua"), str(typ)],
        check=True, capture_output=True, text=True, cwd=src.parent)
    sys.stderr.write(tex.stderr)
    typ.unlink()
    abs_tex, body_tex = tex.stdout.split(MARK)
    # spanning header cells (Typst table.cell(colspan:)) read better centred
    body_tex = re.sub(r"\\multicolumn\{(\d+)\}\{[lr](@\{\})?\}", r"\\multicolumn{\1}{c\2}", body_tex)

    for f in sorted(set(re.findall(r"\\includegraphics(?:\[[^]]*\])?\{([^}]+)\}", body_tex))):
        if not (out / f).exists():
            shutil.copy(src.parent / f, out / f)

    auth = r" \and ".join(
        tex_escape(a["name"])
        + "".join(r"\\ " + tex_escape(a[k]) for k in ("affiliation",) if k in a)
        + (r"\\ \texttt{" + tex_escape(a["email"]) + "}" if "email" in a else "")
        for a in authors)
    bibtex = ""
    if bibfile:
        (out / Path(bibfile).name).write_text(arxiv_bib((src.parent / bibfile).read_text()))
        bibtex = ("\\bibliographystyle{IEEEtran}\n\\bibliography{"
                  + Path(bibfile).stem + "}\n")

    doc = rf"""\documentclass[11pt]{{article}}
% Generated from {src.name} by paper/arxiv/convert.py. Do not edit by hand.
\pdfoutput=1
\pdfminorversion=7 % figures rendered by typst are PDF 1.7
\usepackage[T1]{{fontenc}}
\usepackage[utf8]{{inputenc}}
\usepackage{{lmodern}}
\usepackage{{textcomp}}
\usepackage{{microtype}}
\usepackage[margin=1in]{{geometry}}
\usepackage{{amsmath,amssymb}}
\usepackage{{graphicx}}
\usepackage{{longtable,booktabs,array,calc,multirow}}
\usepackage{{url}}
\usepackage[hidelinks]{{hyperref}}
\setlength{{\emergencystretch}}{{3em}}
\providecommand{{\tightlist}}{{\setlength{{\itemsep}}{{0pt}}\setlength{{\parskip}}{{0pt}}}}
\makeatletter\def\fps@figure{{tbp}}\makeatother
\renewcommand{{\arraystretch}}{{1.15}}
\setlength{{\tabcolsep}}{{4pt}}
\setlength{{\LTcapwidth}}{{\linewidth}}

\title{{{tex_escape(title)}}}
\author{{{auth}}}
\date{{{tex_escape(date)}}}

\begin{{document}}
\maketitle

\begin{{abstract}}
{abs_tex.strip()}
\end{{abstract}}
{(chr(10) + r"\noindent\textbf{Keywords:} " + tex_escape(", ".join(keywords)) + chr(10)) if keywords else ""}
{body_tex.strip()}

{bibtex}\end{{document}}
"""
    (out / "main.tex").write_text(doc)


if __name__ == "__main__":
    main(*sys.argv[1:3])
