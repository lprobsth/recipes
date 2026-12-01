"""Finish cooking (plan 03-04): book used ingredients out of the pantry, end reservations; reservation API."""
import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.contrib import auth
from django.urls import reverse
from django.utils import timezone
from django_scopes import scopes_disabled

from cookbook.models import CookLog, InventoryEntry, InventoryLog, MealPlan, StockReservation
from cookbook.tests.factories import FoodFactory, MealTypeFactory
from cookbook.tests.other.test_recipe_availability import _recipe, _stock

FINISH_URL = 'api:recipe-finish'
RESERVATION_LIST_URL = 'api:stockreservation-list'
RESERVATION_DETAIL_URL = 'api:stockreservation-detail'


@pytest.fixture(autouse=True)
def _no_scopes():
    with scopes_disabled():
        yield


def _finish(client, recipe, used, dry_run=False, **extra):
    r = client.post(reverse(FINISH_URL, args=[recipe.id]), {'used_ingredients': used, 'dry_run': dry_run, **extra}, content_type='application/json')
    assert r.status_code == 200, r.content
    return json.loads(r.content)


def _ingredient_ids(recipe):
    return [i.id for s in recipe.steps.all() for i in s.ingredients.order_by('id')]


def _reserve(c, food, amount, unit, recipe, ingredient=None, mealplan=None):
    return StockReservation.objects.create(food=food, amount=amount, unit=unit, recipe=recipe, ingredient=ingredient, mealplan=mealplan,
                                           expires=timezone.localdate() + timedelta(days=3), created_by=c.user, space=c.space)


def test_books_used_ingredients_expiring_first(ctx, u1_s1):
    used, unused = FoodFactory(space=ctx.space), FoodFactory(space=ctx.space)
    later = _stock(ctx, used, 300, ctx.units['g'], expires=date.today() + timedelta(days=30))
    sooner = _stock(ctx, used, 300, ctx.units['g'], expires=date.today() + timedelta(days=2))
    untouched = _stock(ctx, unused, 300, ctx.units['g'])
    recipe = _recipe(ctx, [(used, 400, ctx.units['g']), (unused, 100, ctx.units['g'])])
    data = _finish(u1_s1, recipe, used=[_ingredient_ids(recipe)[0]])
    assert data['done'] and data['missing'] == []
    amounts = {e.id: e.amount for e in InventoryEntry.objects.filter(id__in=[later.id, sooner.id, untouched.id])}
    assert (amounts[sooner.id], amounts[later.id], amounts[untouched.id]) == (Decimal(0), Decimal(200), Decimal(300))
    log = InventoryLog.objects.filter(entry=later).last()
    assert (log.booking_type, log.old_amount, log.new_amount) == ('remove', Decimal(300), Decimal(200))
    assert recipe.name[:20] in log.note


def test_dry_run_changes_nothing(ctx, u1_s1):
    food = FoodFactory(space=ctx.space)
    entry = _stock(ctx, food, 300, ctx.units['g'])
    recipe = _recipe(ctx, [(food, 100, ctx.units['g'])])
    reservation = _reserve(ctx, food, 100, ctx.units['g'], recipe)
    data = _finish(u1_s1, recipe, used=_ingredient_ids(recipe), dry_run=True)
    assert (data['done'], len(data['bookings']), [r['id'] for r in data['reservations']]) == (False, 1, [reservation.id])
    assert InventoryEntry.objects.get(id=entry.id).amount == Decimal(300)
    assert StockReservation.objects.get(id=reservation.id).released_at is None


def test_units_and_missing(ctx, u1_s1):
    food = FoodFactory(space=ctx.space)
    entry = _stock(ctx, food, Decimal('0.3'), ctx.units['kg'])
    recipe = _recipe(ctx, [(food, 500, ctx.units['g'])])
    data = _finish(u1_s1, recipe, used=_ingredient_ids(recipe))
    assert InventoryEntry.objects.get(id=entry.id).amount == Decimal(0)
    assert (data['bookings'][0]['amount'], data['bookings'][0]['unit_name']) == (0.3, 'kg')
    assert (data['missing'][0]['amount'], data['missing'][0]['unit_name']) == (200, 'g')


def test_servings(ctx, u1_s1):
    food = FoodFactory(space=ctx.space)
    entry = _stock(ctx, food, 1000, ctx.units['g'])
    recipe = _recipe(ctx, [(food, 100, ctx.units['g'])], servings=2)
    _finish(u1_s1, recipe, used=_ingredient_ids(recipe), servings=6)
    assert InventoryEntry.objects.get(id=entry.id).amount == Decimal(700)


def test_reserved_substitute_is_booked_first(ctx, u1_s1):
    beef, mixed = FoodFactory(space=ctx.space), FoodFactory(space=ctx.space)
    beef.substitute.add(mixed)
    beef_entry = _stock(ctx, beef, 500, ctx.units['g'])
    mixed_entry = _stock(ctx, mixed, 500, ctx.units['g'])
    recipe = _recipe(ctx, [(beef, 500, ctx.units['g'])])
    ingredient = recipe.steps.first().ingredients.first()
    _reserve(ctx, mixed, 300, ctx.units['g'], recipe, ingredient=ingredient)
    _finish(u1_s1, recipe, used=[ingredient.id])
    assert (InventoryEntry.objects.get(id=mixed_entry.id).amount, InventoryEntry.objects.get(id=beef_entry.id).amount) == (Decimal(200), Decimal(300))


def test_ends_todays_meal_plan_reservations_and_keeps_others(ctx, u1_s1):
    food = FoodFactory(space=ctx.space)
    _stock(ctx, food, 1000, ctx.units['g'])
    recipe = _recipe(ctx, [(food, 100, ctx.units['g'])])
    meal_type = MealTypeFactory(space=ctx.space, created_by=ctx.user)
    plans = {d: MealPlan.objects.create(recipe=recipe, servings=recipe.servings, meal_type=meal_type, from_date=timezone.now() + timedelta(days=d),
                                        to_date=timezone.now() + timedelta(days=d), created_by=ctx.user, space=ctx.space) for d in (0, 3)}
    later = _reserve(ctx, food, 100, ctx.units['g'], recipe, mealplan=plans[3])
    today = _reserve(ctx, food, 100, ctx.units['g'], recipe, mealplan=plans[0])
    _finish(u1_s1, recipe, used=[])
    assert StockReservation.objects.get(id=today.id).released_at is not None
    assert StockReservation.objects.get(id=later.id).released_at is None


def test_without_meal_plan_ends_oldest_group(ctx, u1_s1):
    food = FoodFactory(space=ctx.space)
    recipe = _recipe(ctx, [(food, 100, ctx.units['g'])])
    oldest = _reserve(ctx, food, 100, ctx.units['g'], recipe)
    newer = _reserve(ctx, food, 100, ctx.units['g'], recipe, mealplan=MealPlan.objects.create(
        recipe=recipe, servings=1, meal_type=MealTypeFactory(space=ctx.space, created_by=ctx.user), from_date=timezone.now() + timedelta(days=5),
        to_date=timezone.now() + timedelta(days=5), created_by=ctx.user, space=ctx.space))
    _finish(u1_s1, recipe, used=[])
    assert (StockReservation.objects.get(id=oldest.id).released_at is not None, StockReservation.objects.get(id=newer.id).released_at is None) == (True, True)


def test_cook_log(ctx, u1_s1):
    recipe = _recipe(ctx, [(FoodFactory(space=ctx.space), 1, None)], servings=2)
    _finish(u1_s1, recipe, used=[], cook_log=True, rating=4, comment='gut', servings=3)
    log = CookLog.objects.get(recipe=recipe)
    assert (log.rating, log.comment, log.servings) == (4, 'gut', Decimal(3))


def test_reservation_api_lists_household_and_releases(ctx, u1_s1, u2_s1):
    food = FoodFactory(space=ctx.space)
    recipe = _recipe(ctx, [(food, 100, ctx.units['g'])])
    mine = _reserve(ctx, food, 100, ctx.units['g'], recipe)
    other_user = auth.get_user(u2_s1)  # not in the household
    StockReservation.objects.create(food=food, amount=1, recipe=recipe, expires=timezone.localdate() + timedelta(days=1), created_by=other_user, space=ctx.space)
    data = json.loads(u1_s1.get(reverse(RESERVATION_LIST_URL)).content)
    assert [r['id'] for r in data['results']] == [mine.id]
    assert (data['results'][0]['recipe_name'], data['results'][0]['unit_name'], data['results'][0]['amount']) == (recipe.name, 'g', 100)
    assert u1_s1.delete(reverse(RESERVATION_DETAIL_URL, args=[mine.id])).status_code == 204
    assert StockReservation.objects.get(id=mine.id).released_at is not None
    assert json.loads(u1_s1.get(reverse(RESERVATION_LIST_URL)).content)['results'] == []
