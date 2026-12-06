"""Changing or removing a meal plan's recipe cleans up its shopping list entries and reservations (roadmap T1)."""
import json
from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone
from django_scopes import scope, scopes_disabled
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from cookbook.helper.shopping_helper import RecipeShoppingEditor
from cookbook.models import MealPlan, ShoppingListEntry, ShoppingListRecipe, StockReservation
from cookbook.tests.factories import FoodFactory, MealTypeFactory
from cookbook.tests.other.test_recipe_availability import _recipe, _stock, _user_space

DETAIL_URL = 'api:mealplan-detail'


@pytest.fixture(autouse=True)
def _no_scopes():
    with scopes_disabled():
        yield


@pytest.fixture
def setup(ctx):
    """Meal plan for recipe A (two foods, one in stock) on the shopping list via the meal plan path; recipe B."""
    ctx.user.userpreference.mealplan_autoexclude_onhand = True
    ctx.user.userpreference.mealplan_autoinclude_related = False
    ctx.user.userpreference.save()
    stocked, bought = FoodFactory(space=ctx.space), FoodFactory(space=ctx.space)
    _stock(ctx, stocked, 500, ctx.units['g'])
    recipe_a = _recipe(ctx, [(stocked, 500, ctx.units['g']), (bought, 1, None)])
    recipe_b = _recipe(ctx, [(FoodFactory(space=ctx.space), 2, None)])
    day = timezone.now() + timedelta(days=2)
    plan = MealPlan.objects.create(recipe=recipe_a, servings=recipe_a.servings, meal_type=MealTypeFactory(space=ctx.space, created_by=ctx.user),
                                   from_date=day, to_date=day, created_by=ctx.user, space=ctx.space)
    request = Request(APIRequestFactory().post('/'))
    request.user, request.space, request.user_space = ctx.user, ctx.space, _user_space(ctx)
    with scope(space=ctx.space):
        RecipeShoppingEditor(request, user=ctx.user, space=ctx.space).create(mealplan=plan, servings=plan.servings)
    return plan, recipe_a, recipe_b, bought


def _patch(client, plan, data):
    r = client.patch(reverse(DETAIL_URL, args=[plan.id]), data, content_type='application/json')
    assert r.status_code == 200, r.content
    return json.loads(r.content)


def test_setup_has_shopping_and_reservation(setup):
    plan, _, _, bought = setup
    assert list(ShoppingListEntry.objects.filter(list_recipe__mealplan=plan).values_list('food_id', flat=True)) == [bought.id]
    assert StockReservation.objects.filter(mealplan=plan, released_at__isnull=True).count() == 1


def test_changing_the_recipe_replaces_the_shopping_list_entries(setup, u1_s1):
    plan, _, recipe_b, _ = setup
    _patch(u1_s1, plan, {'recipe': {'id': recipe_b.id, 'name': recipe_b.name}})
    entries = ShoppingListEntry.objects.filter(list_recipe__mealplan=plan)
    assert {e.ingredient.step_set.first().recipe_set.first().id for e in entries} == {recipe_b.id}
    assert not StockReservation.objects.filter(mealplan=plan, released_at__isnull=True, recipe__in=[setup[1]]).exists()


def test_removing_the_recipe_removes_unbought_entries_and_keeps_bought_ones(setup, u1_s1):
    plan, _, _, bought = setup
    entry = ShoppingListEntry.objects.get(list_recipe__mealplan=plan, food=bought)
    other = ShoppingListEntry.objects.create(food=FoodFactory(space=plan.space), amount=1, list_recipe=entry.list_recipe, created_by=plan.created_by,
                                             space=plan.space, checked=True)
    _patch(u1_s1, plan, {'recipe': None, 'title': 'Reste'})
    assert not ShoppingListEntry.objects.filter(id=entry.id).exists()
    assert ShoppingListEntry.objects.filter(id=other.id).exists()  # already bought
    assert ShoppingListRecipe.objects.filter(mealplan=plan).count() == 1
    assert not StockReservation.objects.filter(mealplan=plan, released_at__isnull=True).exists()


def test_removing_the_recipe_deletes_an_empty_shopping_list_recipe(setup, u1_s1):
    plan = setup[0]
    _patch(u1_s1, plan, {'recipe': None, 'title': 'Reste'})
    assert not ShoppingListRecipe.objects.filter(mealplan=plan).exists()


def test_changing_only_the_servings_scales_as_before(setup, u1_s1):
    plan, _, _, bought = setup
    _patch(u1_s1, plan, {'servings': float(plan.servings) * 2})
    assert ShoppingListEntry.objects.get(list_recipe__mealplan=plan, food=bought).amount == Decimal(2)
    assert StockReservation.objects.filter(mealplan=plan, released_at__isnull=True).count() == 1


def test_plan_not_on_the_shopping_list_stays_off_it(ctx, u1_s1):
    recipe_a = _recipe(ctx, [(FoodFactory(space=ctx.space), 1, None)])
    recipe_b = _recipe(ctx, [(FoodFactory(space=ctx.space), 1, None)])
    day = timezone.now() + timedelta(days=1)
    plan = MealPlan.objects.create(recipe=recipe_a, servings=1, meal_type=MealTypeFactory(space=ctx.space, created_by=ctx.user),
                                   from_date=day, to_date=day, created_by=ctx.user, space=ctx.space)
    _patch(u1_s1, plan, {'recipe': {'id': recipe_b.id, 'name': recipe_b.name}})
    assert not ShoppingListRecipe.objects.filter(mealplan=plan).exists()
