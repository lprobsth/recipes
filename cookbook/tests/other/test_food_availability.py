"""Food availability: "on hand" (flag) and "in stock" (inventory) stay separate, substitutes resolve for both."""
import json

import pytest
from django.contrib import auth
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django_scopes import scope, scopes_disabled

from cookbook.helper.food_availability_helper import annotate_availability, get_availability
from cookbook.models import Food, UserSpace
from cookbook.tests.factories import (FoodFactory, HouseholdFactory, InventoryEntryFactory, InventoryLocationFactory, RecipeFactory,
                                      StepFactory)
from cookbook.tests.other.conftest import _node_pos

FOOD_DETAIL = 'api:food-detail'
RECIPE_DETAIL = 'api:recipe-detail'


@pytest.fixture(autouse=True)
def _no_scopes():
    """Factories run outside a space scope; checks re-enter one where needed."""
    with scopes_disabled():
        yield


@pytest.fixture
def household(space_1, u1_s1):
    user = auth.get_user(u1_s1)
    with scopes_disabled():
        household = HouseholdFactory(space=space_1)
        UserSpace.objects.filter(space=space_1, user=user).update(household=household)
        location = InventoryLocationFactory(space=space_1, household=household, created_by=user)
    return user, household, location


def _stock(food, location, user, amount=1):
    with scopes_disabled():
        return InventoryEntryFactory(food=food, inventory_location=location, amount=amount, space=food.space, created_by=user)


def _availability(food, user):
    with scope(space=food.space):
        user_space = UserSpace.objects.get(space=food.space, user=user)
        return get_availability(Food.objects.get(pk=food.pk), user_space)


def _flags(a):
    return (a['availability_onhand'], a['availability_in_stock'], a['availability_substitute_onhand'], a['availability_substitute_in_stock'])


# ---------------------------------------------------------------- on hand vs. in stock

def test_onhand_only(space_1, household):
    user, _, _ = household
    food = FoodFactory(space=space_1, onhand_users=[user])
    assert _flags(_availability(food, user)) == (True, False, False, False)


def test_stock_only_is_not_onhand(space_1, household):
    user, _, location = household
    food = FoodFactory(space=space_1)
    _stock(food, location, user)
    assert _flags(_availability(food, user)) == (False, True, False, False)


def test_zero_stock_is_not_in_stock(space_1, household):
    user, _, location = household
    food = FoodFactory(space=space_1)
    _stock(food, location, user, amount=0)
    assert _flags(_availability(food, user)) == (False, False, False, False)


def test_other_household_stock_not_counted(space_1, household, u2_s1):
    user, _, _ = household
    other = auth.get_user(u2_s1)
    with scopes_disabled():
        other_location = InventoryLocationFactory(space=space_1, household=HouseholdFactory(space=space_1), created_by=other)
    food = FoodFactory(space=space_1)
    _stock(food, other_location, other)
    assert _flags(_availability(food, user)) == (False, False, False, False)


def test_onhand_by_household_member(space_1, household, u2_s1):
    user, household_obj, _ = household
    member = auth.get_user(u2_s1)
    with scopes_disabled():
        UserSpace.objects.filter(space=space_1, user=member).update(household=household_obj)
    food = FoodFactory(space=space_1, onhand_users=[member])
    assert _availability(food, user)['availability_onhand'] is True


# ---------------------------------------------------------------- substitute rules

def test_explicit_substitute(space_1, household):
    user, _, location = household
    food = FoodFactory(space=space_1)
    sub_onhand = FoodFactory(space=space_1, onhand_users=[user])
    sub_stock = FoodFactory(space=space_1)
    _stock(sub_stock, location, user)
    with scopes_disabled():
        food.substitute.add(sub_onhand)
    assert _flags(_availability(food, user)) == (False, False, True, False)
    with scopes_disabled():
        food.substitute.set([sub_stock])
    assert _flags(_availability(food, user)) == (False, False, False, True)


def test_explicit_substitute_one_way_row(space_1, household):
    """Batch edit writes one-way rows; they are read in the stored direction only."""
    user, _, _ = household
    food = FoodFactory(space=space_1)
    sub = FoodFactory(space=space_1, onhand_users=[user])
    with scopes_disabled():
        Food.substitute.through.objects.create(from_food=sub, to_food=food)
    assert _availability(food, user)['availability_substitute_onhand'] is False


def test_children_substitute(space_1, household):
    user, _, location = household
    parent = FoodFactory(space=space_1)
    child = FoodFactory(space=space_1)
    with scopes_disabled():
        child.move(parent, _node_pos)
    _stock(child, location, user)
    assert _availability(parent, user)['availability_substitute_in_stock'] is False
    with scopes_disabled():
        parent = Food.objects.get(pk=parent.pk)
        parent.substitute_children = True
        parent.save()
    assert _flags(_availability(parent, user)) == (False, False, False, True)


def test_sibling_substitute_excludes_self(space_1, household):
    user, _, location = household
    parent = FoodFactory(space=space_1)
    food = FoodFactory(space=space_1, substitute_siblings=True, onhand_users=[user])
    sibling = FoodFactory(space=space_1)
    with scopes_disabled():
        food.move(parent, _node_pos)
        sibling.move(parent, _node_pos)
    assert _flags(_availability(food, user)) == (True, False, False, False)
    _stock(sibling, location, user)
    assert _flags(_availability(food, user)) == (True, False, False, True)


def test_root_leaf_has_no_tree_substitutes(space_1, household):
    """Root foods without children don't use sibling/children rules."""
    user, _, _ = household
    food = FoodFactory(space=space_1, substitute_siblings=True, substitute_children=True)
    FoodFactory(space=space_1, onhand_users=[user])  # another root food
    assert _availability(food, user)['availability_substitute_onhand'] is False


def test_root_with_children_has_no_siblings(space_1, household):
    """A root food has no parent, so the sibling flag doesn't make other root foods substitutes.
    On a root food the flag only matters as a value that children inherit."""
    user, _, _ = household
    food = FoodFactory(space=space_1, substitute_siblings=True)
    child = FoodFactory(space=space_1)
    child.move(food, _node_pos)
    FoodFactory(space=space_1, onhand_users=[user])  # another root food
    assert _availability(food, user)['availability_substitute_onhand'] is False


def test_root_children_rule_still_works(space_1, household):
    user, _, _ = household
    food = FoodFactory(space=space_1, substitute_siblings=True, substitute_children=True)
    child = FoodFactory(space=space_1, onhand_users=[user])
    child.move(food, _node_pos)
    assert _availability(food, user)['availability_substitute_onhand'] is True


def test_substitutes_are_not_chained(space_1, household):
    user, _, _ = household
    food = FoodFactory(space=space_1)
    middle = FoodFactory(space=space_1)
    end = FoodFactory(space=space_1, onhand_users=[user])
    with scopes_disabled():
        Food.substitute.through.objects.create(from_food=food, to_food=middle)
        Food.substitute.through.objects.create(from_food=middle, to_food=end)
    assert _availability(food, user)['availability_substitute_onhand'] is False


def test_no_user_space_is_never_available(space_1, household):
    user, _, location = household
    food = FoodFactory(space=space_1, onhand_users=[user])
    _stock(food, location, user)
    with scope(space=space_1):
        assert _flags(get_availability(Food.objects.get(pk=food.pk), None)) == (False, False, False, False)


def test_annotation_matches_fallback(space_1, household):
    user, _, location = household
    foods = [FoodFactory(space=space_1, onhand_users=[user]), FoodFactory(space=space_1), FoodFactory(space=space_1)]
    _stock(foods[1], location, user)
    with scopes_disabled():
        foods[2].substitute.add(foods[1])
    with scope(space=space_1):
        user_space = UserSpace.objects.get(space=space_1, user=user)
        annotated = {f.pk: _flags(get_availability(f, user_space)) for f in annotate_availability(Food.objects.filter(pk__in=[f.pk for f in foods]), user_space)}
    assert annotated == {f.pk: _flags(_availability(f, user)) for f in foods}


# ---------------------------------------------------------------- API

def test_api_fields_keep_onhand_and_stock_apart(space_1, household, u1_s1):
    user, _, location = household
    food = FoodFactory(space=space_1)
    sub = FoodFactory(space=space_1)
    _stock(food, location, user)
    _stock(sub, location, user)
    with scopes_disabled():
        food.substitute.add(sub)
    r = json.loads(u1_s1.get(reverse(FOOD_DETAIL, args=[food.id])).content)
    assert (r['food_onhand'], r['food_in_stock'], r['substitute_onhand'], r['substitute_in_stock']) == (False, True, False, True)


def test_api_patch_onhand_returns_new_value(space_1, household, u1_s1):
    food = FoodFactory(space=space_1)
    r = u1_s1.patch(reverse(FOOD_DETAIL, args=[food.id]), {'food_onhand': True}, content_type='application/json')
    assert r.status_code == 200
    assert json.loads(r.content)['food_onhand'] is True
    r = u1_s1.patch(reverse(FOOD_DETAIL, args=[food.id]), {'food_onhand': False}, content_type='application/json')
    assert json.loads(r.content)['food_onhand'] is False


def _recipe_with_ingredients(space, count):
    with scopes_disabled():
        recipe = RecipeFactory(space=space, steps__count=0)
        recipe.steps.add(StepFactory(space=space, ingredients__count=count))
    return recipe


AVAILABILITY_TABLES = ('cookbook_inventoryentry', 'cookbook_food_onhand_users', 'cookbook_food_substitute')


def _recipe_detail_queries(client, recipe):
    """Number of queries touching availability tables (other per-ingredient queries, e.g. shopping lists, are not ours)."""
    with CaptureQueriesContext(connection) as ctx:
        r = client.get(reverse(RECIPE_DETAIL, args=[recipe.id]))
    assert r.status_code == 200
    count = sum(1 for q in ctx.captured_queries if any(t in q['sql'] for t in AVAILABILITY_TABLES))
    return count, json.loads(r.content)


def test_recipe_detail_availability_without_per_ingredient_queries(space_1, household, u1_s1):
    user, _, location = household
    small = _recipe_with_ingredients(space_1, 2)
    large = _recipe_with_ingredients(space_1, 8)
    with scopes_disabled():
        foods = list(Food.objects.filter(ingredient__step__recipe=large))
    foods[0].onhand_users.add(user)
    _stock(foods[1], location, user)

    small_count, _ = _recipe_detail_queries(u1_s1, small)
    large_count, data = _recipe_detail_queries(u1_s1, large)
    assert large_count == small_count

    by_id = {i['food']['id']: i['food'] for s in data['steps'] for i in s['ingredients']}
    assert (by_id[foods[0].id]['food_onhand'], by_id[foods[0].id]['food_in_stock']) == (True, False)
    assert (by_id[foods[1].id]['food_onhand'], by_id[foods[1].id]['food_in_stock']) == (False, True)


# ---------------------------------------------------------------- meal plan auto-exclude (mealplan_autoexclude_onhand)

def _shopping_food_ids(recipe, user, space, exclude_onhand):
    from cookbook.helper.shopping_helper import RecipeShoppingEditor
    request = type('', (object,), {'space': space, 'user': user, 'user_space': UserSpace.objects.get(space=space, user=user)})()
    with scope(space=space):
        editor = RecipeShoppingEditor(request, user=user, space=space)
        return set(editor.get_recipe_ingredients(recipe.id, exclude_onhand=exclude_onhand).values_list('food_id', flat=True))


def test_auto_exclude_skips_onhand_and_substitute_onhand_but_not_stock(space_1, household):
    user, _, location = household
    recipe = _recipe_with_ingredients(space_1, 5)
    foods = list(Food.objects.filter(ingredient__step__recipe=recipe).order_by('id'))
    onhand, via_substitute, in_stock, sub_in_stock, missing = foods

    onhand.onhand_users.add(user)
    via_substitute.substitute.add(FoodFactory(space=space_1, onhand_users=[user]))
    _stock(in_stock, location, user)
    stocked_sub = FoodFactory(space=space_1)
    _stock(stocked_sub, location, user)
    sub_in_stock.substitute.add(stocked_sub)

    assert _shopping_food_ids(recipe, user, space_1, exclude_onhand=True) == {in_stock.id, sub_in_stock.id, missing.id}
    assert _shopping_food_ids(recipe, user, space_1, exclude_onhand=False) == {f.id for f in foods}


# ---------------------------------------------------------------- per-food candidates + availability endpoint

AVAILABILITY_URL = 'api:food-availability'


@pytest.fixture
def food_tree(space_1):
    """root -> (a, b, c), a -> (a1); x and leaf are root foods without children. Every rule is switched on somewhere."""
    root = FoodFactory(space=space_1, substitute_children=True, substitute_siblings=True)
    a = FoodFactory(space=space_1, substitute_siblings=True, substitute_children=True)
    b = FoodFactory(space=space_1)
    c = FoodFactory(space=space_1, substitute_siblings=True)
    a1 = FoodFactory(space=space_1, substitute_siblings=True)
    x = FoodFactory(space=space_1)
    leaf = FoodFactory(space=space_1, substitute_siblings=True, substitute_children=True)
    for child, parent in ((a, root), (b, root), (c, root), (a1, a)):
        # reload both: earlier moves change tree paths that the in-memory objects don't know about
        Food.objects.get(pk=child.pk).move(Food.objects.get(pk=parent.pk), _node_pos)
    foods = {f.name: Food.objects.get(pk=f.pk) for f in (root, a, b, c, a1, x, leaf)}
    Food.substitute.through.objects.create(from_food=foods[b.name], to_food=foods[x.name])  # one-way
    return list(foods.values())


def test_candidates_match_sql_resolver(space_1, food_tree):
    """substitute_candidates_q (one food) and substitute_available_q (bulk) must agree for every pair."""
    from cookbook.helper.food_availability_helper import substitute_available_q, substitute_candidates_q
    with scope(space=space_1):
        foods = [Food.objects.get(pk=f.pk) for f in food_tree]
        for food in foods:
            candidates = set(Food.objects.filter(substitute_candidates_q(food)).values_list('pk', flat=True))
            for other in foods:
                via_sql = Food.objects.filter(pk=food.pk).filter(substitute_available_q(Food.objects.filter(pk=other.pk))).exists()
                assert (other.pk in candidates) == via_sql, (food.name, other.name)


def test_availability_endpoint(space_1, household, u1_s1):
    user, _, location = household
    parent = FoodFactory(space=space_1)
    food = FoodFactory(space=space_1, substitute_siblings=True)
    sibling = FoodFactory(space=space_1, onhand_users=[user])
    listed = FoodFactory(space=space_1)
    food.move(parent, _node_pos)
    sibling.move(parent, _node_pos)
    food = Food.objects.get(pk=food.pk)
    food.substitute.add(listed)
    _stock(listed, location, user)
    _stock(food, location, user, amount=2)
    _stock(food, location, user, amount=0)

    r = u1_s1.get(reverse(AVAILABILITY_URL, args=[food.id]))
    assert r.status_code == 200
    data = json.loads(r.content)
    assert (data['onhand'], data['in_stock'], data['in_stock_entries']) == (False, True, 1)
    by_id = {s['id']: s for s in data['substitutes']}
    assert set(by_id) == {sibling.id, listed.id}
    assert (by_id[sibling.id]['rules'], by_id[sibling.id]['onhand'], by_id[sibling.id]['in_stock']) == (['siblings'], True, False)
    assert (by_id[listed.id]['rules'], by_id[listed.id]['onhand'], by_id[listed.id]['in_stock']) == (['explicit'], False, True)


def test_availability_endpoint_other_space(space_1, space_2, u1_s2):
    food = FoodFactory(space=space_1)
    assert u1_s2.get(reverse(AVAILABILITY_URL, args=[food.id])).status_code == 404
