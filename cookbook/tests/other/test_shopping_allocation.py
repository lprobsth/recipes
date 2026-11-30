"""Buy only what's missing (plan 01b + 02): stock is shared between recipes on the shopping list."""
import json
from decimal import Decimal

import pytest
from django.contrib import auth
from django.urls import reverse
from django_scopes import scope, scopes_disabled
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from cookbook.helper.shopping_allocation_helper import ShoppingAllocation, recipe_items
from cookbook.helper.shopping_helper import RecipeShoppingEditor
from cookbook.models import ShoppingListEntry, ShoppingListRecipe
from cookbook.tests.factories import FoodFactory, HouseholdFactory, InventoryEntryFactory, InventoryLocationFactory, RecipeFactory
from cookbook.tests.other.test_recipe_availability import _recipe, _stock, _user_space

PREVIEW_URL = 'api:recipe-shopping-preview'


@pytest.fixture(autouse=True)
def _no_scopes():
    with scopes_disabled():
        yield


def _allocate(c, *recipes_with_servings):
    with scope(space=c.space):
        items = []
        for recipe, servings in recipes_with_servings:
            items += recipe_items(recipe, Decimal(servings) / Decimal(recipe.servings))
        return ShoppingAllocation(_user_space(c)).allocate(items)


def _one(c, recipe):
    return _allocate(c, (recipe, recipe.servings))[0]


def _on_list(c, food, amount, unit, list_recipe=None, checked=False):
    return ShoppingListEntry.objects.create(food=food, amount=amount, unit=unit, list_recipe=list_recipe, checked=checked,
                                            created_by=c.user, space=c.space)


def _slr(c, recipe):
    return ShoppingListRecipe.objects.create(recipe=recipe, servings=recipe.servings, created_by=c.user, space=c.space)


# ---------------------------------------------------------------- single recipe

def test_statuses(ctx):
    enough, partial, missing, unknown = (FoodFactory(space=ctx.space) for _ in range(4))
    _stock(ctx, enough, 600, ctx.units['g'])
    _stock(ctx, partial, 200, ctx.units['g'])
    _stock(ctx, unknown, 3, ctx.units['zehe'])
    g = ctx.units['g']
    recipe = _recipe(ctx, [(enough, 500, g), (partial, 500, g), (missing, 500, g), (unknown, 10, g)])
    rows = {r['food_id']: r for r in _allocate(ctx, (recipe, recipe.servings))}
    assert (rows[enough.id]['status'], rows[enough.id]['to_buy_amount']) == ('enough', 0)
    assert (rows[partial.id]['status'], rows[partial.id]['to_buy_amount']) == ('partial', Decimal(300))
    assert (rows[missing.id]['status'], rows[missing.id]['to_buy_amount']) == ('missing', Decimal(500))
    assert (rows[unknown.id]['status'], rows[unknown.id]['to_buy_amount']) == ('unknown', Decimal(10))


def test_units_are_converted(ctx):
    food = FoodFactory(space=ctx.space)
    _stock(ctx, food, Decimal('0.2'), ctx.units['kg'])
    _on_list(ctx, food, Decimal('0.1'), ctx.units['kg'])
    row = _one(ctx, _recipe(ctx, [(food, 500, ctx.units['g'])]))
    assert (row['status'], row['stock_amount'], row['on_list_amount'], row['to_buy_amount']) == ('partial', Decimal(200), Decimal(100), Decimal(200))


def test_onhand_and_substitute_onhand_need_nothing(ctx):
    onhand = FoodFactory(space=ctx.space, onhand_users=[ctx.user])
    with_sub = FoodFactory(space=ctx.space)
    with_sub.substitute.add(FoodFactory(space=ctx.space, onhand_users=[ctx.user]))
    ignored = FoodFactory(space=ctx.space, ignore_shopping=True)
    g = ctx.units['g']
    recipe = _recipe(ctx, [(onhand, 1, g), (with_sub, 1, g), (ignored, 1, g)])
    assert [(r['status'], r['to_buy_amount']) for r in _allocate(ctx, (recipe, recipe.servings))] == [('onhand', 0), ('onhand', 0), ('ignored', 0)]


def test_no_amount(ctx):
    salt, pepper = FoodFactory(space=ctx.space), FoodFactory(space=ctx.space)
    _stock(ctx, salt, 1, ctx.units['g'])
    recipe = _recipe(ctx, [{'food': salt, 'amount': 0, 'no_amount': True}, {'food': pepper, 'amount': 0, 'no_amount': True}])
    assert [(r['status'], r['to_buy_amount']) for r in _allocate(ctx, (recipe, recipe.servings))] == [('enough', 0), ('missing', 0)]


def test_servings(ctx):
    food = FoodFactory(space=ctx.space)
    _stock(ctx, food, 500, ctx.units['g'])
    recipe = _recipe(ctx, [(food, 400, ctx.units['g'])], servings=2)
    assert _allocate(ctx, (recipe, 4))[0]['to_buy_amount'] == Decimal(300)


# ---------------------------------------------------------------- sharing stock (1b)

def test_open_entries_count_as_supply(ctx):
    food = FoodFactory(space=ctx.space)
    _stock(ctx, food, 200, ctx.units['g'])
    _on_list(ctx, food, 300, ctx.units['g'])
    _on_list(ctx, food, 1000, ctx.units['g'], checked=True)  # bought already, not supply anymore
    assert _one(ctx, _recipe(ctx, [(food, 500, ctx.units['g'])]))['status'] == 'enough'


def test_open_recipe_on_the_list_claims_its_needs(ctx):
    """The plan's example: A (500 g) is on the list with 300 g, 200 g in stock; B (500 g) must buy 500 g."""
    food = FoodFactory(space=ctx.space)
    _stock(ctx, food, 200, ctx.units['g'])
    a = _recipe(ctx, [(food, 500, ctx.units['g'])])
    _on_list(ctx, food, 300, ctx.units['g'], list_recipe=_slr(ctx, a))
    b = _recipe(ctx, [(food, 500, ctx.units['g'])])
    row = _one(ctx, b)
    assert (row['claimed_amount'], row['to_buy_amount']) == (Decimal(500), Decimal(500))


def test_open_recipe_claims_ingredients_covered_by_stock(ctx):
    """A needed 500 g, all from stock, so A has no entry for it; B still must not get the same stock."""
    food, other = FoodFactory(space=ctx.space), FoodFactory(space=ctx.space)
    _stock(ctx, food, 600, ctx.units['g'])
    a = _recipe(ctx, [(food, 500, ctx.units['g']), (other, 1, None)])
    _on_list(ctx, other, 1, None, list_recipe=_slr(ctx, a))
    b = _recipe(ctx, [(food, 500, ctx.units['g'])])
    assert _one(ctx, b)['to_buy_amount'] == Decimal(400)


def test_finished_recipe_does_not_claim(ctx):
    food = FoodFactory(space=ctx.space)
    _stock(ctx, food, 600, ctx.units['g'])
    a = _recipe(ctx, [(food, 500, ctx.units['g'])])
    _on_list(ctx, FoodFactory(space=ctx.space), 1, None, list_recipe=_slr(ctx, a), checked=True)
    assert _one(ctx, _recipe(ctx, [(food, 500, ctx.units['g'])]))['status'] == 'enough'


def test_recipes_of_one_run_share_stock_in_order(ctx):
    food = FoodFactory(space=ctx.space)
    _stock(ctx, food, 400, ctx.units['g'])
    first = _recipe(ctx, [(food, 300, ctx.units['g'])])
    second = _recipe(ctx, [(food, 300, ctx.units['g'])])
    rows = _allocate(ctx, (first, first.servings), (second, second.servings))
    assert [(r['status'], r['to_buy_amount']) for r in rows] == [('enough', 0), ('partial', Decimal(200))]


def test_other_household_is_ignored(ctx, u2_s1):
    other = auth.get_user(u2_s1)
    location = InventoryLocationFactory(space=ctx.space, household=HouseholdFactory(space=ctx.space), created_by=other)
    food = FoodFactory(space=ctx.space)
    InventoryEntryFactory(food=food, inventory_location=location, amount=500, unit=ctx.units['g'], space=ctx.space, created_by=other)
    ShoppingListEntry.objects.create(food=food, amount=500, unit=ctx.units['g'], created_by=other, space=ctx.space)
    assert _one(ctx, _recipe(ctx, [(food, 500, ctx.units['g'])]))['status'] == 'missing'


# ---------------------------------------------------------------- meal plan path (RecipeShoppingEditor)

def _editor_entries(c, recipe, exclude_onhand):
    c.user.userpreference.mealplan_autoexclude_onhand = exclude_onhand
    c.user.userpreference.mealplan_autoinclude_related = False
    c.user.userpreference.save()
    request = Request(APIRequestFactory().post('/'))
    request.user, request.space, request.user_space = c.user, c.space, _user_space(c)
    with scope(space=c.space):
        editor = RecipeShoppingEditor(request, user=c.user, space=c.space)
        assert editor.create(recipe=recipe, servings=recipe.servings)
        return {e.food_id: e.amount for e in editor._shopping_list_recipe.entries.all()}


def test_meal_plan_path_buys_only_missing_amount(ctx):
    covered, partial, missing = (FoodFactory(space=ctx.space) for _ in range(3))
    _stock(ctx, covered, 500, ctx.units['g'])
    _stock(ctx, partial, 200, ctx.units['g'])
    g = ctx.units['g']
    recipe = _recipe(ctx, [(covered, 500, g), (partial, 500, g), (missing, 500, g)])
    assert _editor_entries(ctx, recipe, exclude_onhand=True) == {partial.id: Decimal(300), missing.id: Decimal(500)}


def test_meal_plan_path_unchanged_without_setting(ctx):
    covered = FoodFactory(space=ctx.space)
    _stock(ctx, covered, 500, ctx.units['g'])
    recipe = _recipe(ctx, [(covered, 500, ctx.units['g'])])
    assert _editor_entries(ctx, recipe, exclude_onhand=False) == {covered.id: Decimal(500)}


def test_meal_plan_path_second_recipe_does_not_reuse_stock(ctx):
    food = FoodFactory(space=ctx.space)
    _stock(ctx, food, 500, ctx.units['g'])
    first = _recipe(ctx, [(food, 500, ctx.units['g']), (FoodFactory(space=ctx.space), 1, None)])
    second = _recipe(ctx, [(food, 500, ctx.units['g'])])
    assert food.id not in _editor_entries(ctx, first, exclude_onhand=True)
    assert _editor_entries(ctx, second, exclude_onhand=True) == {food.id: Decimal(500)}


# ---------------------------------------------------------------- API

def test_preview_endpoint(ctx, u1_s1):
    food = FoodFactory(space=ctx.space)
    _stock(ctx, food, 200, ctx.units['g'])
    recipe = _recipe(ctx, [(food, 250, ctx.units['g'])], servings=2)
    r = u1_s1.post(reverse(PREVIEW_URL), {'recipes': [{'id': recipe.id, 'servings': 4}]}, content_type='application/json')
    assert r.status_code == 200
    data = json.loads(r.content)
    assert (data[0]['recipe_id'], data[0]['ingredients'][0]['status'], data[0]['ingredients'][0]['to_buy_amount']) == (recipe.id, 'partial', 300)
    assert ShoppingListEntry.objects.count() == 0  # preview creates nothing


def test_preview_endpoint_validation_and_permissions(ctx, u1_s1, u2_s1, space_2):
    assert u1_s1.post(reverse(PREVIEW_URL), {'recipes': []}, content_type='application/json').status_code == 400
    private = RecipeFactory(space=ctx.space, private=True, created_by=auth.get_user(u2_s1))
    foreign = RecipeFactory(space=space_2)
    for recipe in (private, foreign):
        assert u1_s1.post(reverse(PREVIEW_URL), {'recipes': [{'id': recipe.id, 'servings': 1}]}, content_type='application/json').status_code == 404
