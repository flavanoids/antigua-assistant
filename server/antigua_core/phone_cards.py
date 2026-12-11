"""Self-contained HTML pages sent to the phone over LocalSend: the open recipe
(or just its ingredients, as a checklist) and a shopping/to-do list.
The route card lives with the trip it describes (commute.render_route_card)."""

import re
from datetime import datetime
from html import escape

_CSS = """
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; padding: 16px; background: #f7fafc; color: #1a202c; }
.card { background: #fff; border-radius: 12px; padding: 20px; box-shadow: 0 4px 6px rgba(0,0,0,.1); max-width: 520px; margin: 0 auto; }
h2 { margin: 0 0 4px; } h3 { margin: 20px 0 8px; font-size: 16px; }
.sub { color: #718096; font-size: 14px; margin-bottom: 8px; } .sub a { color: inherit; }
ul.check { list-style: none; padding: 0; margin: 0; }
ul.check li { padding: 8px 0; border-bottom: 1px solid #e2e8f0; }
ul.check label { display: flex; gap: 10px; align-items: flex-start; cursor: pointer; }
ul.check input { width: 20px; height: 20px; flex: none; margin: 1px 0 0; }
ul.check input:checked + span { text-decoration: line-through; color: #a0aec0; }
.group { font-weight: 600; padding-top: 12px !important; border-bottom: none !important; }
ol { padding-left: 22px; margin: 0; } ol li { padding: 6px 0; line-height: 1.45; }
.asof { color: #a0aec0; font-size: 12px; text-align: center; margin-top: 14px; }
@media (prefers-color-scheme: dark) {
  body { background: #1a202c; color: #f7fafc; } .card { background: #2d3748; }
  ul.check li { border-color: #4a5568; }
}
"""


def _e(s: str) -> str:
    return escape(s, quote=False)


def _page(title: str, body: str, now: datetime | None) -> str:
    now = now or datetime.now()
    return (f'<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f"<title>{_e(title)}</title>\n<style>{_CSS}</style>\n</head>\n<body>\n<div class=\"card\">\n"
            f"{body}\n<div class=\"asof\">From Antigua, {now.strftime('%b %-d, %-I:%M %p').replace('AM', 'am').replace('PM', 'pm')}</div>\n"
            f"</div>\n</body>\n</html>\n")


def _checklist(items: list, groups: list | None = None) -> str:
    """items: lines; groups: [[name, first_idx, last_idx]] headings."""
    heads = {int(g[1]): g[0] for g in groups or [] if g and g[0]}
    out = []
    for i, it in enumerate(items):
        if i in heads:
            out.append(f'<li class="group">{_e(heads[i])}</li>')
        out.append(f'<li><label><input type="checkbox"><span>{_e(it)}</span></label></li>')
    return f'<ul class="check">{"".join(out)}</ul>'


def recipe_card(title: str, ingredients: list, steps: list | None = None, servings: str = "",
                source: str = "", url: str = "", groups: list | None = None,
                now: datetime | None = None) -> str:
    """steps=None: the ingredients only, as a shopping checklist."""
    src = ""
    if source or url:
        link = (f'<a href="{escape(url)}">{_e(source or url)}</a>'
                if url.startswith(("http://", "https://")) else _e(source))
        src = f"From {link}"
    sub = " · ".join(x for x in (_e(servings), src) if x)
    body = [f"<h2>{_e(title)}</h2>", f'<div class="sub">{sub}</div>' if sub else "",
            "<h3>Ingredients</h3>", _checklist(ingredients, groups)]
    if steps:
        body += ["<h3>Steps</h3>", "<ol>" + "".join(f"<li>{_e(s)}</li>" for s in steps) + "</ol>"]
    return _page(title if steps else f"{title}: ingredients", "\n".join(body), now)


def list_card(label: str, items: list, now: datetime | None = None) -> str:
    name = label[:1].upper() + label[1:]
    return _page(name, f"<h2>{_e(name)}</h2>\n<div class=\"sub\">{len(items)} item"
                       f"{'' if len(items) == 1 else 's'}</div>\n{_checklist(items)}", now)


def filename(name: str, ext: str = "html") -> str:
    return (re.sub(r"[^a-z0-9_-]+", "_", name.lower()).strip("_")[:60] or "antigua") + "." + ext
