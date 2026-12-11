"""Offline report renderers. Keep source text out of executable contexts."""
import base64
import hashlib
from html import escape
import re


def clean(value):
    return re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", " ", str(value))


def html(value):
    return escape(clean(value), quote=True)


def md(value):
    # Encode Markdown syntax, raw HTML and table delimiters as character references.
    return "".join(c if c.isalnum() or c in " ./-" else f"&#{ord(c)};" for c in clean(value))


def diagram_label(value):
    return re.sub(r"[^a-zA-Z0-9 ./_@-]", "_", clean(value))[:160]


def identifiers(result):
    return {file["id"]: f"src{n}" for n, file in enumerate(result["sources"], 1)}


def mermaid(response):
    result = response["results"]
    ids = identifiers(result)
    lines = ["flowchart LR"]
    summary = result["summary"]
    lines.append(f'  overview["{summary["resolved"]} of {summary["references"]} references resolved - '
                 f'{summary["selected_diagnostics"]} diagnostics - {summary["workspace_exclusions"]} exclusions"]')
    for key, node in ids.items():
        lines.append(f'  {node}["{diagram_label(key)}"]')
        if key in result["entries"]:
            lines.append(f"  overview --> {node}")
    for i, edge in enumerate(result["relationships"]):
        target = ids.get(edge["target"])
        if not target:
            target = f"gap{i}"
            status = edge["status"] if not edge["target"] else "outside view"
            lines.append(f'  {target}["{diagram_label(status)}"]')
        lines.append(f'  {ids[edge["source"]]} -->|{diagram_label(edge["kind"])} L{edge["line"]}| {target}')
    for i, finding in enumerate(result["findings"]):
        parent = ids.get(finding["file"], "overview")
        text = f'{finding["rule"]} - {finding["outcome"]} - {finding["severity"]}'
        if finding["line"]:
            text += f' L{finding["line"]}'
        lines.append(f'  {parent} -.-> check{i}["{diagram_label(text)}"]')
    return "\n".join(lines)


def sections(response):
    result = response["results"]
    yield "Governance", ("Outcome", "Severity", "Control", "Evidence", "Review"), [
        (f["outcome"], f["severity"], f["rule"] + " / " + f["title"],
         (f["file"], f["line"]), " ".join(filter(None, (
             f["detail"], f["recommendation"],
             "Exception through " + f["expires"] if "expires" in f else ""))))
        for f in result["findings"]]
    yield "Configured flow", ("Source", "Declaration", "Name", "Scope"), [
        ((s["file"], s["line"]), s["kind"], s["name"], s["scope"]) for s in result["flow"]]
    yield "Dependencies", ("Caller", "Kind", "Destination", "Status"), [
        ((e["source"], e["line"]), e["kind"], (e["target"], None), e["status"])
        for e in result["relationships"]]
    yield "Coverage gaps", ("Diagnostic", "Location"), [
        (d["code"], (d.get("path"), d.get("line"))) for d in response["diagnostics"]]


def location(cell, ids, mode):
    fmt = html if mode == "html" else md
    if not isinstance(cell, tuple):
        return fmt(cell)
    key, line = cell
    if not key:
        return "—"
    text = fmt(key) + (f" (L{int(line)})" if line else "")
    anchor = ids.get(key)
    if not anchor:
        return text
    if mode == "html":
        return f'<a href="#{anchor}">{text}</a>'
    return f"[{text}](#{anchor})"


def summary_lines(response):
    result = response["results"]
    s = result["summary"]
    yield "Entry points / " + (", ".join(result["entries"]) or "None identified")
    yield (f'{s["files"]} files · {s["resolved"]}/{s["references"]} observed references resolved · '
           f'{s["workspace_exclusions"]} workspace exclusions · {s["selected_diagnostics"]} selected diagnostics')
    yield " · ".join(f"{count} {key}" for key, count in s["findings"].items())
    yield "Start at an entry file. Follow its caller lines to shared definitions, then check environment and artifact declarations."
    yield "Indexed generation " + response["generation"] + " · " + response["status"]
    if result["run"] is not None:
        yield "Supplied run only · " + " · ".join(f"{k} = {v}" for k, v in sorted(result["run"].items()))
    else:
        yield "No run evidence supplied. Duration and cost are unknown."
    if response["coverage"]["omitted_diagnostics"]:
        yield f'{response["coverage"]["omitted_diagnostics"]} more diagnostics omitted by limit.'
    yield from result["limitations"]


def markdown(response):
    result = response["results"]
    ids = identifiers(result)
    fence = chr(96) * 3
    lines = ["# Pipeline review", "", *("- " + md(value) for value in summary_lines(response)),
             "", "## Dependency map", "", fence + "mermaid", mermaid(response), fence]
    for title, headers, rows in sections(response):
        lines.extend(["", "## " + title, ""])
        if not rows:
            lines.append("No evidence in this view.")
            continue
        lines.extend(["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)])
        for row in rows:
            lines.append("| " + " | ".join(location(cell, ids, "md") for cell in row) + " |")
    lines.extend(["", "## Source register", ""])
    for item in result["sources"]:
        key = item["id"]
        lines.extend(["### " + ids[key], "",
                      f'{md(key)} · {md(item["platform"])} · {md(item["revision"])} · {item["fingerprint"]}', ""])
    return "\n".join(lines)


STYLE = """
:root{color-scheme:light;--teal:#08665c;--ink:#162a39;--line:#d0dce1}
body{margin:0;background:#f3f6f6;color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:1160px;margin:auto;padding:2rem 4vw 6rem}
header{background:#113548;color:white;padding:1.6rem 2rem;border-radius:12px}
h1{margin:0 0 1rem;font-size:2rem}p{margin:.35rem 0;overflow-wrap:anywhere}
nav{display:flex;gap:1rem;flex-wrap:wrap;align-items:center;margin:1rem 0}
input{font:inherit;padding:.6rem;width:min(25rem,75vw);border:1px solid #78909c;border-radius:6px}
a{color:var(--teal);text-underline-offset:3px}
details{background:white;border:1px solid var(--line);border-radius:9px;padding:1rem;margin:1rem 0;overflow:auto}
summary{cursor:pointer;font-size:1.2rem;font-weight:650}
table{border-collapse:collapse;width:100%;margin-top:1rem;font-size:.92rem}
th,td{text-align:left;padding:.7rem;border-bottom:1px solid var(--line);vertical-align:top;overflow-wrap:anywhere}
th{background:#e7f0f1}td:first-child{font-weight:600}
.fail td:first-child{color:#a22121}.unknown td:first-child{color:#865600}.pass td:first-child{color:var(--teal)}
tr:target{background:#fff2bc}code{overflow-wrap:anywhere}pre{white-space:pre-wrap;overflow-wrap:anywhere}
.routes{display:grid;gap:.75rem;margin-top:1rem;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr))}
.routes article{border-left:3px solid var(--teal);padding:.65rem 1rem;background:#f3f7f8;overflow-wrap:anywhere}
.routes ul{margin:.35rem 0;padding-left:1.2rem}
@media print{nav{display:none}main{padding:0}details{overflow:visible}tr{break-inside:avoid}}
"""
SCRIPT = """
const field=document.querySelector('input');
const rows=[...document.querySelectorAll('tbody tr')];
function filter(){
  const term=field.value.toLowerCase();
  for(const row of rows) row.hidden=!row.textContent.toLowerCase().includes(term);
  document.querySelector('output').textContent=rows.filter(r=>!r.hidden).length+' visible rows';
}
field.addEventListener('input',filter);
document.querySelector('button').addEventListener('click',()=>{field.value='';filter()});
document.addEventListener('click',event=>{
  const link=event.target.closest('a');
  if(link){field.value='';filter();document.querySelector('#sources').open=true}
});
filter();
"""


def routes(result, ids):
    groups = {}
    for edge in result["relationships"]:
        groups.setdefault(edge["source"], []).append(edge)
    if not groups:
        return ""
    cards = []
    for key, edges in groups.items():
        items = []
        for edge in edges:
            dest = (location((edge["target"], None), ids, "html") if edge["target"]
                    else html(edge["status"]))
            items.append(f'<li>L{edge["line"]} · {html(edge["kind"])} → {dest}</li>')
        cards.append('<article><strong>' + location((key, None), ids, "html")
                     + '</strong><ul>' + "".join(items) + '</ul></article>')
    return ('<details open><summary>Dependency map</summary><div class="routes">'
            + "".join(cards) + '</div></details>')


def html_page(response):
    result = response["results"]
    ids = identifiers(result)
    digest = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
    lines = ['<!doctype html><html lang="en"><head><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width,initial-scale=1">',
             '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
             f"script-src 'sha256-{digest}'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">",
             '<title>Pipeline review</title>', '<style>' + STYLE + '</style></head><body><main>',
             '<header><h1>Pipeline review</h1>',
             *("<p>" + html(value) + "</p>" for value in summary_lines(response)),
             '</header><nav><label>Filter tables <input type="search" placeholder="File, control or status"></label>',
             '<button type="button">Clear</button><output aria-live="polite"></output></nav>',
             routes(result, ids)]
    for title, headers, rows in sections(response):
        lines.append(f"<details open><summary>{title} ({len(rows)})</summary>")
        if rows:
            lines.append("<table><thead><tr>" + "".join(f"<th>{v}</th>" for v in headers) + "</tr></thead><tbody>")
            for row in rows:
                css = row[0] if title == "Governance" else ""
                lines.append(f'<tr class="{html(css)}">' + "".join(
                    "<td>" + location(cell, ids, "html") + "</td>" for cell in row) + "</tr>")
            lines.append("</tbody></table>")
        else:
            lines.append("<p>No evidence in this view.</p>")
        lines.append("</details>")
    lines.append('<details open id="sources"><summary>Source register</summary><table><thead>'
                 '<tr><th>File</th><th>Platform</th><th>Revision</th><th>Fingerprint</th></tr></thead><tbody>')
    for item in result["sources"]:
        lines.append(f'<tr id="{ids[item["id"]]}">' + "".join(
            "<td>" + html(item[key]) + "</td>" for key in ("id", "platform", "revision", "fingerprint")) + "</tr>")
    lines.extend(["</tbody></table></details>", "<details><summary>Mermaid source</summary><pre>",
                  html(mermaid(response)), "</pre></details>", "<script>" + SCRIPT + "</script></main></body></html>"])
    return "\n".join(lines)
