"""Surface the times and yields the recipe author actually supplied."""
from html import escape
from pathlib import PurePosixPath


FIELDS = (
    ('prep_time', 'Prep'), ('cook_time', 'Cook'), ('additional_time', 'Additional time'),
    ('total_time', 'Total'), ('servings', 'Servings'), ('yield', 'Yield'),
)


def on_page_content(html, *, page, config, files):
    path = PurePosixPath(page.file.src_uri)
    if path.parts[0] != 'recipes' or path.name == 'index.md':
        return html
    details = []
    for key, label in FIELDS:
        value = page.meta.get(key)
        if type(value) in (str, int, float) and str(value).strip():
            details.append(f'<div><dt>{label}</dt><dd>{escape(str(value))}</dd></div>')
    if not details:
        return html
    block = '<dl class="cb-recipe-details" aria-label="Recipe details">' + ''.join(details) + '</dl>'
    return html.replace('</h1>', '</h1>\n' + block, 1)
