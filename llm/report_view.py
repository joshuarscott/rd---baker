"""Render a standalone, printable view of a localized report."""

from html import escape
import re


LOCALES = {"french": "fr", "spanish": "es", "haitian-creole": "ht", "urdu": "ur"}
SOURCE_LABELS = dict(zip(LOCALES, (
    "Voir le texte anglais", "Ver el texto en inglés", "Gade tèks anglè a", "انگریزی متن دیکھیں",
)))
COUNTS = re.compile(r"(.+?) \((\d+) (.+?): (#[0-9]+(?:, #[0-9]+)*)\)")
STYLE = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body { margin: 0; background: #f3f7f5; color: #17312e;
  font: 1rem/1.65 system-ui, sans-serif; }
main { max-width: 58rem; margin: auto; padding: clamp(1rem, 5vw, 3.5rem); }
header { background: #123a35; color: #fff; padding: clamp(1.25rem, 5vw, 2.5rem);
  border-radius: 1rem; }
.brand { font-weight: 700; letter-spacing: .04em; color: #b9ebd8; }
h1 { font-size: clamp(1.35rem, 3.5vw, 2.1rem); line-height: 1.4; margin: .5rem 0; }
header p { margin: .75rem 0 0; color: #dceee8; }
header a { display: inline-block; margin-block-start: .75rem; color: #fff; }
section { margin-block-start: 2rem; }
h2 { margin: 0 0 .6rem; font-size: 1.2rem; overflow-wrap: anywhere; }
article { background: white; border: 1px solid #ccdcd6;
  border-inline-start: .3rem solid #297961; border-radius: .6rem;
  padding: 1rem 1.25rem; margin-block-end: .75rem; break-inside: avoid; }
h3 { margin: 0; font-size: 1rem; }
.refs { font-family: ui-monospace, monospace; font-size: .85rem;
  color: #415b55; overflow-wrap: anywhere; margin: .25rem 0 .8rem; }
h4 { margin: .75rem 0 .2rem; color: #234b41; }
ul { margin-block: .2rem .6rem; padding-inline-start: 1.4rem; }
li + li { margin-block-start: .35rem; }
details { margin-block-start: .25rem; font-size: .9rem; color: #415b55; }
summary { cursor: pointer; width: fit-content; }
details p { padding: .4rem .65rem; margin: .3rem 0 0; background: #eef5f2; }
.fallback { padding: .35rem .6rem; background: #fff0d2; color: #593a08;
  border-radius: .3rem; }
a:focus-visible { outline: 2px solid #afe8d1; outline-offset: 4px; }
@media print {
  body, header, article { background: white; color: black; }
  header { padding: 0; } header p, .brand, header a { color: black; }
  main { padding: 0; }
}
"""


def render_report_html(report, language, text_filename, review_label, source_quotes=()):
    """Use localized text as content, escaping anything supplied by the model."""
    draft_title, source_note, *lines = report.splitlines()
    locale = LOCALES[language]
    direction = "rtl" if locale == "ur" else "ltr"
    body = []
    area_open = incident_open = list_open = False
    marker = f"[{review_label}] "
    sources = iter(source_quotes)

    for line in lines:
        if not line:
            continue
        if line.startswith("  - "):
            if not list_open:
                body.append("<ul>")
                list_open = True
            quote = line[4:]
            source = next(sources, "")
            if quote.startswith(marker):
                body.append(f'<li class="fallback">{escape(review_label)}<br>'
                            f'<span lang="en" dir="ltr">{escape(quote[len(marker):])}</span></li>')
            else:
                body.append(f"<li>{escape(quote)}")
                if source:
                    body.append(f"<details><summary>{escape(SOURCE_LABELS[language])}</summary>"
                                f'<p lang="en" dir="ltr">{escape(source)}</p></details>')
                body.append("</li>")
            continue
        if list_open:
            body.append("</ul>")
            list_open = False

        match = COUNTS.fullmatch(line)
        if match:
            if incident_open:
                body.append("</article>")
            label, count, noun, ids = match.groups()
            body.append(f"<article><h3>{escape(label)} · {escape(count)} {escape(noun)}</h3>"
                        f'<p class="refs" dir="ltr">{escape(ids)}</p>')
            incident_open = True
        elif incident_open and line.endswith(":"):
            body.append(f"<h4>{escape(line[:-1])}</h4>")
        else:
            if incident_open:
                body.append("</article>")
                incident_open = False
            if area_open:
                body.append("</section>")
            body.append(f'<section><h2 dir="auto">{escape(line)}</h2>')
            area_open = True

    if list_open:
        body.append("</ul>")
    if incident_open:
        body.append("</article>")
    if area_open:
        body.append("</section>")

    heading = escape(draft_title)
    note, _, suffix = source_note.partition("report.txt")
    link = '<a href="report.txt" lang="en" dir="ltr">report.txt</a>'
    return (
        f'<!doctype html><html lang="{locale}" dir="{direction}"><head>'
        '<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>ReliefDesk · {heading}</title><style>{STYLE}</style></head>"
        '<body><main><header><div class="brand" lang="en">ReliefDesk</div>'
        f"<h1>{heading}</h1><p>{escape(note)}{link}{escape(suffix)}</p>"
        f'<a href="{escape(text_filename, quote=True)}" dir="ltr">{escape(text_filename)}</a>'
        "</header>" + "\n".join(body) + "</main></body></html>\n"
    )
