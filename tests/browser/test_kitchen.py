"""Use actual recipe pages at the kitchen counter."""
from urllib.parse import urljoin, urlsplit

import pytest
from playwright.sync_api import expect


BISCUITS = '/recipes/baking/Blueberry%20Butter%20Swim%20Biscuits/'


def test_ingredient_checklist_remembers_this_recipe_and_can_start_over(page, cookbook):
    page.goto(urljoin(page.url, BISCUITS))
    article = page.locator('article.md-content__inner')
    checks = article.get_by_role('checkbox')
    expect(checks).to_have_count(9, timeout=2000)  # butter bath, dough and glaze; no steps
    milk = article.get_by_role('checkbox', name='2–3 tablespoons milk')
    article.get_by_text('2–3 tablespoons milk', exact=True).click()
    expect(milk).to_be_checked()
    page.reload()
    expect(milk).to_be_checked()
    expect(article.get_by_role('status')).to_have_text('1 of 9 checked')
    page.goto(urljoin(page.url, '/recipes/mains/chili/'))
    expect(article.get_by_role('checkbox', checked=True)).to_have_count(0)
    page.go_back()
    expect(milk).to_be_checked()
    article.get_by_role('button', name='Reset checklist').click()
    expect(article.get_by_role('checkbox', checked=True)).to_have_count(0)
    page.reload()
    expect(milk).not_to_be_checked()


def test_jump_to_method_and_print_only_the_open_recipe(page, cookbook):
    page.set_viewport_size({'width': 360, 'height': 740})
    page.goto(urljoin(page.url, '/recipes/baking/morningGlory/'))
    actions = page.get_by_role('navigation', name='Recipe shortcuts')
    expect(actions).to_be_visible(timeout=1500)
    actions.get_by_role('link', name='Method').click()
    assert urlsplit(page.url).fragment == 'directions'
    actions.get_by_role('link', name='Ingredients').click()
    assert urlsplit(page.url).fragment == 'ingredients'
    page.evaluate('window.print = () => { document.body.dataset.printed = location.pathname; }')
    actions.get_by_role('button', name='Print recipe').click()
    expect(page.locator('body')).to_have_attribute('data-printed', '/recipes/baking/morningGlory/')
    page.emulate_media(media='print')
    expect(actions).to_be_hidden()
    expect(page.get_by_role('button', name='Reset checklist')).to_be_hidden()
    expect(page.locator('article h2#directions')).to_be_visible()


def test_every_recipe_opens_with_a_title_readable_ingredients_and_method(page, cookbook, site):
    root = urljoin(page.url, '/')
    problems = []
    recipes = sorted((site / 'recipes').glob('*/*/index.html'))
    assert recipes
    for recipe in recipes:
        path = recipe.parent.relative_to(site).as_posix() + '/'
        assert page.goto(urljoin(root, path)).ok
        article = page.locator('article.md-content__inner')
        if not article.locator('h1').inner_text().strip():
            problems.append(f'{path}: blank title')
        if not article.get_by_role('checkbox').count():
            problems.append(f'{path}: no ingredient checklist')
        if not article.locator('.cb-recipe-shortcuts a', has_text='Method').count():
            problems.append(f'{path}: no method shortcut')
        content = article.inner_text()
        if ':contentReference[' in content or 'oaicite:' in content or '\ntitle:' in content:
            problems.append(f'{path}: raw metadata or citation in recipe')
    assert not problems, '\n'.join(problems)


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_recipe_details_work_without_scripts_and_never_guess_times(page, cookbook):
    page.goto(urljoin(page.url, '/recipes/mains/parm_turnips/'))
    details = page.locator('article dl[aria-label="Recipe details"]')
    expect(details).to_be_visible(timeout=1500)
    assert dict(zip(details.locator('dt').all_inner_texts(), details.locator('dd').all_inner_texts())) == {
        'Prep': '15 minutes', 'Cook': '1 hour 15 minutes', 'Additional time': '15 minutes',
        'Total': '1 hour 45 minutes', 'Servings': '6',
    }
    page.goto(urljoin(page.url, '/recipes/baking/mg2/'))
    expect(details).to_contain_text('14–16 muffins')
    page.goto(urljoin(page.url, '/recipes/mains/002_meatloaf/'))
    expect(details).to_have_count(0)
    expect(page.get_by_role('heading', name='Ingredients', exact=True)).to_be_visible()
