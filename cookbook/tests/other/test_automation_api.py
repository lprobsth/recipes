"""Automation API (roadmap A1/A2): stock-aware PUT /api/recipe/{id}/shopping/ and the fork feature list."""
import json
from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone
from django_scopes import scopes_disabled

from cookbook.helper.fork_features import FORK_FEATURES
from cookbook.models import MealPlan, ShoppingList, ShoppingListEntry, ShoppingListRecipe, StockReservation
from cookbook.tests.factories import FoodFactory, MealTypeFactory
from cookbook.tests.other.test_recipe_availability import _recipe, _stock

SHOPPING_URL = 'api:recipe-shopping'


@pytest.fixture(autouse=True)
def _no_scopes():
    with scopes_disabled():
        yield


def _preference(c, exclude_onhand):
    c.user.userpreference.mealplan_autoexclude_onhand = exclude_onhand
    c.user.userpreference.mealplan_autoinclude_related = False
    c.user.userpreference.save()


def _put(client, recipe, data, status=200):
    r = client.put(reverse(SHOPPING_URL, args=[recipe.id]), data, content_type='application/json')
    assert r.status_code == status, r.content
    return json.loads(r.content) if r.content else None


def _entries(data):
    return {e.food_id: e.amount for e in ShoppingListEntry.objects.filter(list_recipe_id=data['list_recipe'])}


@pytest.fixture
def stocked(ctx):
    """recipe with 500 g of a food that has 200 g in stock, and 1 piece of a food without stock"""
    food, other = FoodFactory(space=ctx.space), FoodFactory(space=ctx.space)
    _stock(ctx, food, 200, ctx.units['g'])
    recipe = _recipe(ctx, [(food, 500, ctx.units['g']), (other, 1, None)], servings=2)
    return recipe, food, other


def test_without_ingredients_key_does_not_crash(ctx, u1_s1, stocked):
    """upstream bug: a missing ingredients list raised TypeError (id__in=None)"""
    _preference(ctx, exclude_onhand=False)
    recipe, food, other = stocked
    data = _put(u1_s1, recipe, {'servings': 2})
    assert _entries(data) == {food.id: Decimal(500), other.id: Decimal(1)}


def test_explicit_ingredients_work_and_keep_full_amounts_by_default(ctx, u1_s1, stocked):
    """upstream bug: explicit ingredient ids were passed on as a values queryset and broke the editor"""
    _preference(ctx, exclude_onhand=True)
    recipe, food, other = stocked
    ingredient = recipe.steps.first().ingredients.get(food=food)
    data = _put(u1_s1, recipe, {'servings': 2, 'ingredients': [ingredient.id]})
    assert _entries(data) == {food.id: Decimal(500)}
    assert not StockReservation.objects.exists()


def test_consider_stock_true_with_explicit_ingredients(ctx, u1_s1, stocked):
    _preference(ctx, exclude_onhand=False)
    recipe, food, other = stocked
    ingredient = recipe.steps.first().ingredients.get(food=food)
    data = _put(u1_s1, recipe, {'servings': 2, 'ingredients': [ingredient.id], 'consider_stock': True})
    assert _entries(data) == {food.id: Decimal(300)}
    reservation = StockReservation.objects.get(list_recipe_id=data['list_recipe'])
    assert (reservation.food_id, reservation.amount) == (food.id, Decimal(200))


def test_consider_stock_false_overrides_the_preference(ctx, u1_s1, stocked):
    _preference(ctx, exclude_onhand=True)
    recipe, food, other = stocked
    data = _put(u1_s1, recipe, {'servings': 2, 'consider_stock': False})
    assert _entries(data) == {food.id: Decimal(500), other.id: Decimal(1)}
    assert not StockReservation.objects.exists()


def test_omitted_consider_stock_keeps_the_previous_behaviour(ctx, u1_s1, stocked):
    _preference(ctx, exclude_onhand=True)
    recipe, food, other = stocked
    data = _put(u1_s1, recipe, {'servings': 2})
    assert _entries(data) == {food.id: Decimal(300), other.id: Decimal(1)}


def test_shopping_lists(ctx, u1_s1, stocked, space_2):
    recipe, food, other = stocked
    target = ShoppingList.objects.create(name='Samstag', space=ctx.space)
    foreign = ShoppingList.objects.create(name='fremd', space=space_2)
    data = _put(u1_s1, recipe, {'servings': 2, 'consider_stock': False, 'shopping_lists': [target.id, foreign.id]})
    for entry in ShoppingListEntry.objects.filter(list_recipe_id=data['list_recipe']):
        assert list(entry.shopping_lists.values_list('id', flat=True)) == [target.id]
    _put(u1_s1, recipe, {'servings': 2, 'shopping_lists': 'x'}, status=400)


def test_substitutions(ctx, u1_s1):
    beef, mixed = FoodFactory(space=ctx.space), FoodFactory(space=ctx.space)
    beef.substitute.add(mixed)
    _stock(ctx, mixed, 300, ctx.units['g'])
    recipe = _recipe(ctx, [(beef, 500, ctx.units['g'])], servings=2)
    ingredient = recipe.steps.first().ingredients.first()
    data = _put(u1_s1, recipe, {'servings': 2, 'consider_stock': True, 'substitutions': [{'ingredient_id': ingredient.id, 'food_id': mixed.id}]})
    assert _entries(data) == {beef.id: Decimal(200)}
    assert list(StockReservation.objects.filter(list_recipe_id=data['list_recipe']).values_list('food_id', 'amount')) == [(mixed.id, Decimal(300))]


def test_delete_before_shopping_releases_reservations(ctx, u1_s1, stocked):
    recipe, food, other = stocked
    data = _put(u1_s1, recipe, {'servings': 2, 'consider_stock': True})
    reservation = StockReservation.objects.get(list_recipe_id=data['list_recipe'])
    _put(u1_s1, recipe, {'servings': -1, 'list_recipe': data['list_recipe']})
    assert not ShoppingListRecipe.objects.filter(id=data['list_recipe']).exists()
    assert StockReservation.objects.get(id=reservation.id).released_at is not None


def test_delete_after_shopping_keeps_reservations(ctx, u1_s1, stocked):
    recipe, food, other = stocked
    data = _put(u1_s1, recipe, {'servings': 2, 'consider_stock': True})
    ShoppingListEntry.objects.filter(list_recipe_id=data['list_recipe']).update(checked=True)
    reservation = StockReservation.objects.get(list_recipe_id=data['list_recipe'])
    _put(u1_s1, recipe, {'servings': -1, 'list_recipe': data['list_recipe']})
    assert StockReservation.objects.get(id=reservation.id).released_at is None


@pytest.mark.parametrize('as_object', [True, False])
def test_mealplan_as_id_or_object(ctx, u1_s1, stocked, as_object):
    recipe = stocked[0]
    day = timezone.now() + timedelta(days=1)
    plan = MealPlan.objects.create(recipe=recipe, servings=2, meal_type=MealTypeFactory(space=ctx.space, created_by=ctx.user),
                                   from_date=day, to_date=day, created_by=ctx.user, space=ctx.space)
    data = _put(u1_s1, recipe, {'servings': 2, 'consider_stock': True, 'mealplan': {'id': plan.id} if as_object else plan.id})
    assert ShoppingListRecipe.objects.get(id=data['list_recipe']).mealplan_id == plan.id
    assert StockReservation.objects.get(list_recipe_id=data['list_recipe']).mealplan_id == plan.id


def test_server_settings_list_fork_features(a_u):
    data = json.loads(a_u.get(reverse('api:server-settings-current')).content)
    assert data['features'] == list(FORK_FEATURES)
    assert 'recipe-shopping-stock' in data['features']
