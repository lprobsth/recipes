"""Amount-aware recipe availability (plan 01a): status rules, unit conversion, substitutes, API."""
import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.contrib import auth
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django_scopes import scope, scopes_disabled

from cookbook.helper.food_availability_helper import substitute_available_q
from cookbook.helper.recipe_availability_helper import RecipeAvailability, recipe_availability
from cookbook.models import Food, Ingredient, Unit, UnitConversion, UserSpace
from cookbook.tests.factories import (FoodFactory, HouseholdFactory, InventoryEntryFactory, InventoryLocationFactory, RecipeFactory,
                                      StepFactory)
from cookbook.tests.other.conftest import _node_pos

DETAIL_URL = 'api:recipe-availability'
OVERVIEW_URL = 'api:recipe-availability-overview'


@pytest.fixture(autouse=True)
def _no_scopes():
    with scopes_disabled():
        yield


@pytest.fixture
def ctx(space_1, u1_s1):
    """User with household, inventory location and units g / kg (base units) and Zehe (custom)."""
    user = auth.get_user(u1_s1)
    household = HouseholdFactory(space=space_1)
    UserSpace.objects.filter(space=space_1, user=user).update(household=household)
    location = InventoryLocationFactory(space=space_1, household=household, created_by=user)
    units = {
        'g': Unit.objects.create(name='g', base_unit='g', space=space_1),
        'kg': Unit.objects.create(name='kg', base_unit='kg', space=space_1),
        'zehe': Unit.objects.create(name='Zehe', space=space_1),
        'stk': Unit.objects.create(name='Stück', space=space_1),
    }
    return type('Ctx', (), {'space': space_1, 'user': user, 'household': household, 'location': location, 'units': units})


def _user_space(c):
    return UserSpace.objects.get(space=c.space, user=c.user)


def _stock(c, food, amount, unit, expires=None):
    return InventoryEntryFactory(food=food, inventory_location=c.location, amount=amount, unit=unit, space=c.space,
                                 created_by=c.user, expires=expires)


def _recipe(c, ingredients, servings=2):
    """ingredients: list of (food, amount, unit) or Ingredient kwargs dicts"""
    recipe = RecipeFactory(space=c.space, steps__count=0, servings=servings)
    step = StepFactory(space=c.space, ingredients__count=0)
    for spec in ingredients:
        kwargs = spec if isinstance(spec, dict) else {'food': spec[0], 'amount': spec[1], 'unit': spec[2]}
        step.ingredients.add(Ingredient.objects.create(space=c.space, **kwargs))
    recipe.steps.add(step)
    return recipe


def _check(c, recipe, servings=None):
    with scope(space=c.space):
        return recipe_availability(recipe, _user_space(c), servings=servings)


def _status(c, recipe, servings=None):
    return [r['status'] for r in _check(c, recipe, servings)['ingredients']]


# ---------------------------------------------------------------- own food

def test_onhand_is_enough(ctx):
    food = FoodFactory(space=ctx.space, onhand_users=[ctx.user])
    assert _status(ctx, _recipe(ctx, [(food, 500, ctx.units['g'])])) == ['enough']


def test_stock_enough_partial_missing(ctx):
    enough, partial, missing = (FoodFactory(space=ctx.space) for _ in range(3))
    _stock(ctx, enough, 500, ctx.units['g'])
    _stock(ctx, partial, 200, ctx.units['g'])
    result = _check(ctx, _recipe(ctx, [(enough, 500, ctx.units['g']), (partial, 500, ctx.units['g']), (missing, 500, ctx.units['g'])]))
    rows = {r['food_id']: r for r in result['ingredients']}
    assert rows[enough.id]['status'] == 'enough'
    assert (rows[partial.id]['status'], rows[partial.id]['missing_amount'], rows[partial.id]['own_amount']) == ('partial', Decimal(300), Decimal(200))
    assert (rows[missing.id]['status'], rows[missing.id]['own_amount']) == ('missing', None)
    assert (result['summary']['total'], result['summary']['available']) == (3, 1)


def test_tolerance(ctx):
    food = FoodFactory(space=ctx.space)
    _stock(ctx, food, Decimal('499.99'), ctx.units['g'])
    assert _status(ctx, _recipe(ctx, [(food, 500, ctx.units['g'])])) == ['enough']


def test_base_unit_conversion(ctx):
    food = FoodFactory(space=ctx.space)
    _stock(ctx, food, Decimal('0.6'), ctx.units['kg'])
    result = _check(ctx, _recipe(ctx, [(food, 500, ctx.units['g'])]))
    assert result['ingredients'][0]['status'] == 'enough'
    assert result['ingredients'][0]['own_amount'] == Decimal(600)


def test_custom_food_conversion(ctx):
    garlic = FoodFactory(space=ctx.space)
    UnitConversion.objects.create(base_amount=1, base_unit=ctx.units['zehe'], converted_amount=5, converted_unit=ctx.units['g'], food=garlic,
                                  space=ctx.space, created_by=ctx.user)
    _stock(ctx, garlic, 3, ctx.units['zehe'])
    assert _status(ctx, _recipe(ctx, [(garlic, 10, ctx.units['g'])])) == ['enough']  # 3 Zehen = 15 g


def test_not_convertible_is_unknown(ctx):
    garlic = FoodFactory(space=ctx.space)
    _stock(ctx, garlic, 3, ctx.units['zehe'])
    assert _status(ctx, _recipe(ctx, [(garlic, 10, ctx.units['g'])])) == ['unknown']


def test_no_unit_matches_no_unit(ctx):
    eggs = FoodFactory(space=ctx.space)
    _stock(ctx, eggs, 6, None)
    assert _status(ctx, _recipe(ctx, [(eggs, 3, None)])) == ['enough']
    assert _status(ctx, _recipe(ctx, [(eggs, 3, ctx.units['stk'])])) == ['unknown']


def test_no_amount(ctx):
    salt, pepper = FoodFactory(space=ctx.space), FoodFactory(space=ctx.space)
    _stock(ctx, salt, 1, ctx.units['g'])
    recipe = _recipe(ctx, [{'food': salt, 'amount': 0, 'no_amount': True}, {'food': pepper, 'amount': 0, 'no_amount': True}])
    assert _status(ctx, recipe) == ['enough', 'missing']


def test_not_counted(ctx):
    ignored = FoodFactory(space=ctx.space, ignore_shopping=True)
    counted = FoodFactory(space=ctx.space)
    recipe = _recipe(ctx, [(ignored, 1, None), {'note': 'Sauce', 'is_header': True, 'amount': 0}, (counted, 1, None)])
    result = _check(ctx, recipe)
    assert [r['food_id'] for r in result['ingredients']] == [counted.id]
    assert result['summary']['total'] == 1


def test_servings_factor(ctx):
    food = FoodFactory(space=ctx.space)
    _stock(ctx, food, 500, ctx.units['g'])
    recipe = _recipe(ctx, [(food, 400, ctx.units['g'])], servings=2)
    assert _status(ctx, recipe) == ['enough']
    result = _check(ctx, recipe, servings=4)
    assert (result['ingredients'][0]['status'], result['ingredients'][0]['needed_amount'], result['ingredients'][0]['missing_amount']) == ('partial', Decimal(800), Decimal(300))


def test_expired_still_counts_but_is_marked(ctx):
    food = FoodFactory(space=ctx.space)
    _stock(ctx, food, 500, ctx.units['g'], expires=date.today() - timedelta(days=1))
    row = _check(ctx, _recipe(ctx, [(food, 500, ctx.units['g'])]))['ingredients'][0]
    assert (row['status'], row['expired']) == ('enough', True)


def test_sub_recipe_step_is_included(ctx):
    inner_food = FoodFactory(space=ctx.space)
    inner = _recipe(ctx, [(inner_food, 1, None)])
    outer = _recipe(ctx, [(FoodFactory(space=ctx.space), 1, None)])
    outer.steps.add(StepFactory(space=ctx.space, ingredients__count=0, step_recipe=inner))
    assert inner_food.id in [r['food_id'] for r in _check(ctx, outer)['ingredients']]


def test_other_household_and_no_user_space(ctx, u2_s1):
    other = auth.get_user(u2_s1)
    other_location = InventoryLocationFactory(space=ctx.space, household=HouseholdFactory(space=ctx.space), created_by=other)
    food = FoodFactory(space=ctx.space, onhand_users=[other])
    InventoryEntryFactory(food=food, inventory_location=other_location, amount=500, unit=ctx.units['g'], space=ctx.space, created_by=other)
    recipe = _recipe(ctx, [(food, 100, ctx.units['g'])])
    assert _status(ctx, recipe) == ['missing']
    with scope(space=ctx.space):
        assert [r['status'] for r in recipe_availability(recipe, None)['ingredients']] == ['missing']


# ---------------------------------------------------------------- substitutes

def test_substitute_onhand_and_stock(ctx):
    a, b = FoodFactory(space=ctx.space), FoodFactory(space=ctx.space)
    sub_onhand = FoodFactory(space=ctx.space, onhand_users=[ctx.user])
    sub_stock = FoodFactory(space=ctx.space)
    _stock(ctx, sub_stock, 500, ctx.units['g'])
    a.substitute.add(sub_onhand)
    b.substitute.add(sub_stock)
    result = _check(ctx, _recipe(ctx, [(a, 500, ctx.units['g']), (b, 500, ctx.units['g'])]))
    assert [r['status'] for r in result['ingredients']] == ['substitute', 'substitute']
    assert result['ingredients'][1]['substitutes'] == [{'id': sub_stock.id, 'name': sub_stock.name, 'onhand': False, 'amount': Decimal(500)}]


def test_combined_and_partial_with_substitutes(ctx):
    beef = FoodFactory(space=ctx.space)
    pork = FoodFactory(space=ctx.space)
    beef.substitute.add(pork)
    _stock(ctx, beef, 200, ctx.units['g'])
    _stock(ctx, pork, 400, ctx.units['g'])
    assert _status(ctx, _recipe(ctx, [(beef, 500, ctx.units['g'])])) == ['combined']
    row = _check(ctx, _recipe(ctx, [(beef, 700, ctx.units['g'])]))['ingredients'][0]
    assert (row['status'], row['missing_amount']) == ('partial', Decimal(100))


def test_substitute_uses_its_own_conversion(ctx):
    shallot, onion = FoodFactory(space=ctx.space), FoodFactory(space=ctx.space)
    shallot.substitute.add(onion)
    UnitConversion.objects.create(base_amount=1, base_unit=ctx.units['stk'], converted_amount=80, converted_unit=ctx.units['g'], food=onion,
                                  space=ctx.space, created_by=ctx.user)
    _stock(ctx, onion, 2, ctx.units['stk'])
    assert _status(ctx, _recipe(ctx, [(shallot, 150, ctx.units['g'])])) == ['substitute']  # 2 onions = 160 g


def test_own_stock_is_not_its_own_substitute(ctx):
    food = FoodFactory(space=ctx.space)
    Food.substitute.through.objects.create(from_food=food, to_food=food)
    _stock(ctx, food, 100, ctx.units['g'])
    row = _check(ctx, _recipe(ctx, [(food, 500, ctx.units['g'])]))['ingredients'][0]
    assert (row['status'], row['substitutes']) == ('partial', [])


def test_python_matching_agrees_with_sql_resolver(ctx):
    """The in-memory substitute matching must give the same result as substitute_available_q for every pair."""
    root = FoodFactory(space=ctx.space, substitute_children=True, substitute_siblings=True)
    a = FoodFactory(space=ctx.space, substitute_siblings=True, substitute_children=True)
    b, c, x = FoodFactory(space=ctx.space), FoodFactory(space=ctx.space, substitute_siblings=True), FoodFactory(space=ctx.space)
    a1 = FoodFactory(space=ctx.space, substitute_siblings=True)
    for child, parent in ((a, root), (b, root), (c, root), (a1, a)):
        Food.objects.get(pk=child.pk).move(Food.objects.get(pk=parent.pk), _node_pos)
    Food.substitute.through.objects.create(from_food=Food.objects.get(pk=b.pk), to_food=Food.objects.get(pk=x.pk))
    with scope(space=ctx.space):
        foods = list(Food.objects.filter(pk__in=[f.pk for f in (root, a, b, c, a1, x)]))
        checker = RecipeAvailability(_user_space(ctx))
        checker.available = foods
        matched = checker._substitutes(foods)
        for food in foods:
            for other in foods:
                via_sql = other.pk != food.pk and Food.objects.filter(pk=food.pk).filter(substitute_available_q(Food.objects.filter(pk=other.pk))).exists()
                assert (other in matched[food.id]) == via_sql, (food.name, other.name)


# ---------------------------------------------------------------- performance + API

def _overview_queries(client, recipes):
    ids = ','.join(str(r.id) for r in recipes)
    with CaptureQueriesContext(connection) as queries:
        r = client.get(reverse(OVERVIEW_URL) + f'?ids={ids}')
    assert r.status_code == 200
    return len(queries.captured_queries), json.loads(r.content)


def test_overview_query_count_independent_of_recipes(ctx, u1_s1):
    food = FoodFactory(space=ctx.space)
    _stock(ctx, food, 500, ctx.units['g'])
    few = [RecipeFactory(space=ctx.space) for _ in range(2)]
    many = [RecipeFactory(space=ctx.space) for _ in range(6)]
    _overview_queries(u1_s1, few)  # warm up caches
    few_count, _ = _overview_queries(u1_s1, few)
    many_count, data = _overview_queries(u1_s1, many)
    assert many_count == few_count
    assert {d['recipe_id'] for d in data} == {r.id for r in many}


def test_detail_endpoint(ctx, u1_s1):
    food = FoodFactory(space=ctx.space)
    _stock(ctx, food, 500, ctx.units['g'])
    recipe = _recipe(ctx, [(food, 400, ctx.units['g'])], servings=2)
    data = json.loads(u1_s1.get(reverse(DETAIL_URL, args=[recipe.id]) + '?servings=4').content)
    assert (data['servings'], data['ingredients'][0]['status'], data['ingredients'][0]['missing_amount']) == (4, 'partial', 300)
    assert data['summary'] == {'total': 1, 'available': 0, 'enough': 0, 'substitute': 0, 'combined': 0, 'partial': 1, 'unknown': 0, 'missing': 0}
    assert u1_s1.get(reverse(DETAIL_URL, args=[recipe.id]) + '?servings=abc').status_code == 400
    assert u1_s1.get(reverse(DETAIL_URL, args=[recipe.id]) + '?servings=0').status_code == 400


def test_overview_hides_foreign_private_recipes_and_other_spaces(ctx, u1_s1, u2_s1, space_2):
    other = auth.get_user(u2_s1)
    mine = RecipeFactory(space=ctx.space)
    private = RecipeFactory(space=ctx.space, private=True, created_by=other)
    foreign_space = RecipeFactory(space=space_2)
    _, data = _overview_queries(u1_s1, [mine, private, foreign_space])
    assert [d['recipe_id'] for d in data] == [mine.id]
    assert u1_s1.get(reverse(DETAIL_URL, args=[foreign_space.id])).status_code == 404


def test_overview_limits(ctx, u1_s1):
    assert u1_s1.get(reverse(OVERVIEW_URL) + '?ids=' + ','.join(str(i) for i in range(101))).status_code == 400
    assert u1_s1.get(reverse(OVERVIEW_URL) + '?ids=a,b').status_code == 400
