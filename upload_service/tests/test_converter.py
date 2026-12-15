import io
import json
import os
from unittest.mock import Mock

import pytest


KEY = 'stub-key-not-real'
MODEL = 'test/vision'
RECIPE = {'title': 'Corn cakes', 'tags': ['breakfast'], 'ingredients': ['1 cup cornmeal'], 'instructions': ['Mix well.']}
URL = 'https://recipes.example.com/corn-cakes'


@pytest.fixture
def converter():
    from upload_service import converter
    return converter


class StubReply(io.BytesIO):
    status: int = 200


class StubProvider:
    """Stands in for the HTTPS peer: records the request, replays a canned reply."""

    def __init__(self, monkeypatch):
        self.connection = Mock()
        self.constructor = Mock(return_value=self.connection)
        monkeypatch.setattr('http.client.HTTPSConnection', self.constructor)
        self.respond()

    @property
    def payload(self):
        return json.loads(self.connection.request.call_args.kwargs['body'])

    def respond(self, recipe=RECIPE, items=(), trailing=(), status=200, raw=None, text=None):
        message = {'type': 'message', 'role': 'assistant', 'status': 'completed',
                   'content': [{'type': 'output_text',
                                'text': json.dumps(recipe) if text is None else text}]}
        body = {'status': 'completed', 'output': [*items, message, *trailing]}
        reply = StubReply(json.dumps(body).encode() if raw is None else raw)
        reply.status = status
        self.connection.getresponse.return_value = reply
        return self


@pytest.fixture
def provider(monkeypatch):
    return StubProvider(monkeypatch)


@pytest.fixture
def upload(tmp_path):
    (tmp_path / '01-aabbccddeeff.png').write_bytes(b'img')
    return {'title': 'Family recipe', 'notes': 'Back of the card.', 'source_url': '',
            'submitted_by': 'secret@example.com', 'submitter_guid': 'private-guid',
            'files': [{'kind': 'image', 'filename': '01-aabbccddeeff.png', 'size': 3,
                       'content_type': 'image/png', 'original_name': 'private-family-name.png'}]}


def test_image_converts_to_cookbook_format_without_caller_metadata(tmp_path, upload, provider, converter):
    md = converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    assert md == ('---\ntitle: "Corn cakes"\ntags: ["breakfast"]\n---\n\n# Corn cakes\n\n'
                  '## Ingredients\n\n- 1 cup cornmeal\n\n## Instructions\n\n1. Mix well.\n')
    assert provider.constructor.call_args.args == ('openrouter.ai',)
    assert 0 < provider.constructor.call_args.kwargs['timeout'] <= 120
    assert provider.connection.request.call_args.args == ('POST', '/api/v1/responses')
    headers = provider.connection.request.call_args.kwargs['headers']
    assert headers['Authorization'] == 'Bearer ' + KEY
    body = provider.connection.request.call_args.kwargs['body'].decode()
    assert all(s not in body for s in (KEY, 'secret@example.com', 'private-guid', 'private-family-name'))
    payload = provider.payload
    assert payload['model'] == MODEL and 'tools' not in payload
    content = payload['input'][0]['content']
    assert 'Back of the card.' in content[0]['text']
    assert content[1]['image_url'] == 'data:image/png;base64,aW1n'


def test_description_is_requested_and_rendered_under_the_title(tmp_path, upload, provider, converter):
    description = 'Cornmeal cakes are cooked on a hot griddle until golden.'
    provider.respond(recipe=dict(RECIPE, description=description, instructions=['Cook on a hot griddle until golden.']))
    md = converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    assert 'description' in provider.payload['instructions']
    assert f'description: "{description}"\n' in md
    assert f'# Corn cakes\n\n{description}\n\n## Ingredients' in md
    provider.connection.request.assert_called_once()


@pytest.mark.parametrize('description', [
    None, ['not text'], '   ', 'x' * 181, 'Corn cakes', 'More at https://example.org',
    'Email me@example.org', 'Cakes [click](javascript:alert(1))', 'Cakes <img src=x>',
    'Cakes\n## Ingredients', 'Cakes {onclick=run()}', '## New section', 'Cakes\x00',
])
def test_bad_description_is_omitted_without_losing_the_draft(
        tmp_path, upload, provider, converter, description):
    original = converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    provider.respond(recipe=dict(RECIPE, description=description))
    assert converter.generate_recipe(tmp_path, upload, KEY, MODEL) == original


def test_pdf_uses_file_data_in_attachment_order(tmp_path, upload, provider, converter):
    pdf_name = '02-aabbccddeeff.pdf'
    (tmp_path / pdf_name).write_bytes(b'pdf')
    upload['files'].append({'kind': 'document', 'content_type': 'application/pdf', 'pages': 1,
                            'size': 3, 'filename': pdf_name, 'original_name': 'do-not-send.pdf'})
    converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    parts = provider.payload['input'][0]['content']
    assert [p['type'] for p in parts] == ['input_text', 'input_image', 'input_file']
    assert parts[2] == {'type': 'input_file', 'filename': 'attachment-2.pdf',
                        'file_data': 'data:application/pdf;base64,cGRm'}


@pytest.mark.parametrize('bad', ['over-budget', 'size-mismatch', 'wrong-kind', 'traversal', 'symlink',
                                 'manifest.json', 'too-many', 'no-source', 'oversized-notes'])
def test_invalid_or_too_large_inputs_never_reach_provider(bad, tmp_path, upload, provider, converter, monkeypatch):
    item = upload['files'][0]
    if bad == 'over-budget':
        monkeypatch.setattr(converter, 'MAX_ATTACHMENT_BYTES', 5, raising=False)
        upload['files'].append(dict(item))
    elif bad == 'size-mismatch':
        item['size'] = 1
    elif bad == 'wrong-kind':
        item['content_type'] = 'application/pdf'
    elif bad == 'traversal':
        item['filename'] = '../card.png'
    elif bad == 'symlink':
        name = item['filename']
        (tmp_path / 'link.png').symlink_to(tmp_path / name)
        item['filename'] = 'link.png'
    elif bad == 'manifest.json':
        item['filename'] = bad
        (tmp_path / bad).write_bytes(b'img')
    elif bad == 'too-many':
        upload['files'] *= 21
    elif bad == 'no-source':
        upload['files'] = []
    else:
        upload['notes'] = 'x' * 5001
    with pytest.raises(converter.PermanentFailure):
        converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    provider.constructor.assert_not_called()


def _link_manifest():
    return {'title': 'From a blog', 'notes': '', 'source_url': URL, 'files': [],
            'submitted_by': 'secret@example.com'}


def _fetched(**overrides):
    item = {'type': 'openrouter:web_fetch', 'status': 'completed', 'httpStatus': 200,
            'url': URL, 'content': '# Corn cakes\n\nMix well.'}
    item.update(overrides)
    return item


def test_public_link_is_fetched_provider_side_with_bounded_domains(tmp_path, provider, converter):
    provider.respond(items=[_fetched()])
    md = converter.generate_recipe(tmp_path, _link_manifest(), KEY, MODEL)
    assert md.startswith('---\ntitle: "Corn cakes"') and '## Instructions' in md
    payload = provider.payload
    tool = payload['tools'][0]
    assert tool['type'] == 'openrouter:web_fetch'
    assert tool['parameters']['max_uses'] == 1 and tool['parameters']['max_content_tokens'] > 0
    assert payload['max_tool_calls'] == 1 and 'input_image' not in json.dumps(payload)
    assert URL in payload['input'][0]['content'][0]['text']
    assert 'secret@example.com' not in json.dumps(payload)
    # The only peer contacted is the provider; the caller's URL is never fetched here.
    provider.constructor.assert_called_once_with('openrouter.ai', timeout=90)


@pytest.mark.parametrize('url', ['http://insecure.example.com/r', 'https://127.0.0.1/r',
                                 'https://10.0.0.9/r', 'https://[::1]/r', 'https://user:pw@example.com/r',
                                 'https://example.com:8443/r', 'https://localhost/r',
                                 'https://printer.local/r', 'file:///etc/passwd', '', 'not a url'])
def test_unusable_or_private_links_fail_closed(url, tmp_path, provider, converter):
    manifest = _link_manifest()
    manifest['source_url'] = url
    with pytest.raises(converter.PermanentFailure):
        converter.generate_recipe(tmp_path, manifest, KEY, MODEL)
    provider.constructor.assert_not_called()


@pytest.mark.parametrize('fetch', [
    _fetched(status='failed', error='HTTP 404: Page not found'),
    _fetched(httpStatus=403, content='blocked'),
    _fetched(content='   '),
    _fetched(url='https://elsewhere.example.com/x'),
], ids=['failed', 'blocked', 'empty', 'wrong-page'])
def test_a_link_without_a_usable_fetch_never_yields_a_recipe(fetch, tmp_path, provider, converter):
    provider.respond(items=[fetch])
    with pytest.raises(converter.PermanentFailure):
        converter.generate_recipe(tmp_path, _link_manifest(), KEY, MODEL)


def test_a_link_with_no_fetch_at_all_fails_closed(tmp_path, provider, converter):
    with pytest.raises(converter.PermanentFailure):
        converter.generate_recipe(tmp_path, _link_manifest(), KEY, MODEL)


# --- transport and provider failures --------------------------------------


@pytest.mark.parametrize('status', [408, 429, 500, 502, 503])
def test_transient_provider_errors_are_retryable(status, tmp_path, upload, provider, converter):
    provider.respond(status=status)
    with pytest.raises(Exception) as caught:
        converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    assert not isinstance(caught.value, converter.PermanentFailure)


def test_unreadable_reply_is_retryable(tmp_path, upload, provider, converter):
    provider.respond(raw=b'<html>gateway</html>')
    with pytest.raises(Exception) as caught:
        converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    assert not isinstance(caught.value, converter.PermanentFailure)


@pytest.mark.parametrize('status', [400, 401, 402, 403, 404, 422])
def test_rejected_requests_are_permanent(status, tmp_path, upload, provider, converter):
    provider.respond(status=status)
    with pytest.raises(converter.PermanentFailure):
        converter.generate_recipe(tmp_path, upload, KEY, MODEL)


@pytest.mark.parametrize('raw', [b'not json at all', b'null', b'[]'], ids=['unparseable', 'null', 'not-an-object'])
def test_an_unreadable_envelope_is_retryable(raw, tmp_path, upload, provider, converter):
    provider.respond(raw=raw)
    with pytest.raises(Exception) as caught:
        converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    assert not isinstance(caught.value, converter.PermanentFailure)


@pytest.mark.parametrize('recipe', [
    {'title': 'No sections'},
    {'title': 'Empty', 'tags': [], 'ingredients': [], 'instructions': ['Mix.']},
    {'title': 'Wrong shape', 'tags': 'breakfast', 'ingredients': ['a'], 'instructions': ['b']},
    {'title': 'Bad item', 'tags': [], 'ingredients': [{'text': 'a'}], 'instructions': ['b']},
    {'title': 'x' * 400, 'tags': [], 'ingredients': ['a'], 'instructions': ['b']},
], ids=['missing-sections', 'empty-ingredients', 'tags-not-a-list', 'non-text-item', 'long-title'])
def test_an_incomplete_recipe_is_permanent(recipe, tmp_path, upload, provider, converter):
    provider.respond(recipe=recipe)
    with pytest.raises(converter.PermanentFailure):
        converter.generate_recipe(tmp_path, upload, KEY, MODEL)


def test_no_recipe_found_is_permanent(tmp_path, upload, provider, converter):
    provider.respond(recipe=None)
    with pytest.raises(converter.PermanentFailure):
        converter.generate_recipe(tmp_path, upload, KEY, MODEL)


def test_missing_tags_become_an_empty_list(tmp_path, upload, provider, converter):
    provider.respond(recipe={'title': 'Corn cakes', 'ingredients': ['1 cup cornmeal'],
                             'instructions': ['Mix well.']})
    assert 'tags: []' in converter.generate_recipe(tmp_path, upload, KEY, MODEL)


# Nothing requires the submitter to name the recipe: the card usually carries its
# own name, and when the model returns none the submission is still worth
# rendering rather than failing on a missing field.

def test_a_recipe_the_submitter_did_not_name_is_named_from_the_card(tmp_path, upload, provider, converter):
    upload['title'] = ''
    provider.respond(recipe={'title': "Nana's corn cakes", 'tags': [], 'ingredients': ['1 cup cornmeal'],
                             'instructions': ['Mix well.']})
    assert converter.generate_recipe(tmp_path, upload, KEY, MODEL).startswith(
        '---\ntitle: "Nana\'s corn cakes"')


def test_a_recipe_the_model_left_unnamed_keeps_the_submitter_title(tmp_path, upload, provider, converter):
    provider.respond(recipe={'tags': [], 'ingredients': ['1 cup cornmeal'], 'instructions': ['Mix well.']})
    assert 'title: "Family recipe"' in converter.generate_recipe(tmp_path, upload, KEY, MODEL)


def test_a_recipe_with_no_name_anywhere_is_still_rendered(tmp_path, upload, provider, converter):
    upload['title'] = ''
    upload['files'][0]['original_name'] = 'IMG_0042.HEIC'   # a camera name says nothing
    provider.respond(recipe={'tags': [], 'ingredients': ['1 cup cornmeal'], 'instructions': ['Mix well.']})
    md = converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    assert md.startswith('---\ntitle: "Untitled recipe"')
    assert '- 1 cup cornmeal' in md and '1. Mix well.' in md


def test_an_unnamed_link_submission_takes_its_name_from_the_address(tmp_path, provider, converter):
    provider.respond(items=[_fetched()], recipe={'tags': [], 'ingredients': ['1 cup cornmeal'],
                                                 'instructions': ['Mix well.']})
    md = converter.generate_recipe(tmp_path, dict(_link_manifest(), title=''), KEY, MODEL)
    assert md.startswith('---\ntitle: "Corn cakes"')


@pytest.mark.parametrize('manifest,expected', [
    ({'title': 'Family recipe', 'files': [{'original_name': 'nanas-scones.jpg'}]}, 'Family recipe'),
    ({'files': [{'original_name': 'nanas-scones.jpg'}]}, 'Nanas scones'),
    ({'files': [{'original_name': 'Nana’s scones.JPG'}]}, 'Nana’s scones'),
    ({'files': [{'original_name': 'IMG_0042.HEIC'}]}, ''),
    ({'files': [{'original_name': 'scan.pdf'}, {'original_name': 'page-2.jpg'}]}, ''),
    ({'files': [{'original_name': 'card-front.jpg'}, {'original_name': 'card-back.jpg'}]}, ''),
    ({'files': [{'original_name': 'page-2.jpg'}, {'original_name': 'sourdough-starter.pdf'}]}, 'Sourdough starter'),
    ({'source_url': 'https://recipes.example.com/the-best-corn-cakes'}, 'The best corn cakes'),
    ({'source_url': 'https://recipes.example.com/potato-soup.html'}, 'Potato soup'),
    ({'source_url': 'https://recipes.example.com/8875fee5-1caa-468e-958e-c0ef8578549a/'}, ''),
    ({'source_url': 'https://recipes.example.com/?recipe=12345'}, ''),
    ({'source_url': 'ftp://recipes.example.com/pie'}, ''),
    ({}, ''),
], ids=['submitter-title-wins', 'from-the-file-name', 'unicode-file-name', 'camera-name',
        'all-generic-file-names', 'scan-of-a-card', 'first-readable-file-name', 'from-the-link', 'link-with-suffix',
        'opaque-link-id', 'link-query-only', 'not-a-web-link', 'nothing-at-all'])
def test_a_derived_name_only_ever_comes_from_something_readable(manifest, expected, converter):
    assert converter.derived_title(manifest) == expected


def test_model_markup_and_links_are_stripped_from_the_markdown(tmp_path, upload, provider, converter):
    provider.respond(recipe={
        'title': 'Corn cakes :contentReference[oaicite:0]{index=0}',
        'tags': ['breakfast', 'See https://spam.example.com', 'corn cakes'],
        'ingredients': ['1 cup cornmeal', 'Email secret@example.com', '1/2 cup milk'],
        'instructions': ['Mix well.', 'Bake at 350F for 20 minutes.']})
    md = converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    assert 'oaicite' not in md and 'contentReference' not in md
    assert 'https://spam.example.com' not in md and 'secret@example.com' not in md
    assert md.count('---') == 2 and 'title: "Corn cakes"' in md
    assert '- 1 cup cornmeal' in md and '- 1/2 cup milk' in md
    assert 'tags: ["breakfast", "corn cakes"]' in md


def test_an_oversized_model_reply_is_permanent(tmp_path, upload, provider, converter):
    provider.respond(recipe={'title': 'Huge', 'tags': ['x' * 5000], 'ingredients': ['y' * 200000],
                             'instructions': ['z']})
    with pytest.raises(converter.PermanentFailure):
        converter.generate_recipe(tmp_path, upload, KEY, MODEL)


def test_a_failed_envelope_is_retryable(tmp_path, upload, provider, converter):
    provider.respond(status='failed')
    provider.connection.getresponse.return_value = StubReply(json.dumps(
        {'status': 'failed', 'output': []}).encode())
    with pytest.raises(Exception) as caught:
        converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    assert not isinstance(caught.value, converter.PermanentFailure)


def test_frontmatter_cannot_be_injected_through_model_text(tmp_path, upload, provider, converter):
    provider.respond(recipe={'title': 'Corn cakes\ntags: [evil]\n---\n# injected',
                             'tags': ['breakfast\nsource: http://x'], 'ingredients': ['1 cup cornmeal'],
                             'instructions': ['Mix well.']})
    lines = converter.generate_recipe(tmp_path, upload, KEY, MODEL).splitlines()
    assert lines[0] == '---' and lines[3] == '---'      # exactly one frontmatter block
    assert lines[1] == 'title: "Corn cakes tags: [evil] --- # injected"'
    assert lines[2] == 'tags: []'                       # the link-carrying tag is dropped
    assert lines[4] == '' and lines[5] == '# Corn cakes tags: [evil] --- # injected'
    assert not any(line.startswith(('source:', 'tags: [evil]')) for line in lines)


def test_a_non_regular_attachment_is_refused_without_reading_it(tmp_path, upload, provider, converter):
    os.remove(tmp_path / '01-aabbccddeeff.png')
    os.mkfifo(tmp_path / '01-aabbccddeeff.png')
    with pytest.raises(converter.PermanentFailure):
        converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    provider.constructor.assert_not_called()


def test_files_take_precedence_over_a_link(tmp_path, upload, provider, converter):
    upload['source_url'] = URL
    converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    assert 'tools' not in provider.payload and provider.constructor.call_count == 1


def test_a_completed_reply_without_a_message_is_retryable(tmp_path, upload, provider, converter):
    provider.connection.getresponse.return_value = StubReply(
        json.dumps({'status': 'completed', 'output': []}).encode())
    with pytest.raises(Exception) as caught:
        converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    assert not isinstance(caught.value, converter.PermanentFailure)


# Observed live against OpenRouter with a thinking model: the reply interleaves
# reasoning items around the message, and the JSON arrives inside a Markdown
# fence. Both are presentation details of a usable recipe.

REASONING = {'type': 'reasoning', 'status': 'completed',
             'content': [{'type': 'reasoning_text', 'text': 'Working through the card.'}]}


def test_a_reasoning_item_after_the_message_still_yields_the_recipe(tmp_path, upload, provider, converter):
    provider.respond(items=[REASONING], trailing=[REASONING])
    md = converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    assert md.startswith('---\ntitle: "Corn cakes"')
    assert '1. Mix well.' in md


def test_a_fenced_json_reply_still_yields_the_recipe(tmp_path, upload, provider, converter):
    provider.respond(text='```json\n' + json.dumps(RECIPE) + '\n```')
    assert 'title: "Corn cakes"' in converter.generate_recipe(tmp_path, upload, KEY, MODEL)


def test_a_reply_with_no_json_at_all_is_still_permanent(tmp_path, upload, provider, converter):
    provider.respond(text='I could not read that card clearly enough.')
    with pytest.raises(converter.PermanentFailure):
        converter.generate_recipe(tmp_path, upload, KEY, MODEL)


# A thinking model spends its budget before it writes anything: on a two-page card
# deepseek-v4.1-flash returned 4096 of 4096 output tokens as reasoning and an empty
# message, which is a lost draft rather than a bad submission.

def test_the_reply_budget_leaves_room_for_a_thinking_model(tmp_path, upload, provider, converter):
    converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    assert provider.payload['max_output_tokens'] >= 8192


def test_a_reply_that_arrived_empty_is_retryable(tmp_path, upload, provider, converter):
    provider.respond(text='')
    with pytest.raises(Exception) as caught:
        converter.generate_recipe(tmp_path, upload, KEY, MODEL)
    assert not isinstance(caught.value, converter.PermanentFailure)
