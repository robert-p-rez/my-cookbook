"""Use actual recipe pages at the kitchen counter."""
from urllib.parse import urljoin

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
