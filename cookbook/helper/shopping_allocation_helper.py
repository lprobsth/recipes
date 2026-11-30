"""Buy only what's missing: shares the household's stock between recipes on the shopping list (plan 01b + 02).

Nothing is reserved or stored. Per food, in the unit of the ingredient being added:

- supply  = household stock (amount > 0) + open (unchecked) shopping list entries of the household
- claimed = full needs of recipes already on the shopping list that are still open
            (a ShoppingListRecipe with at least one unchecked entry), at their servings
- to buy  = clamp(claimed + earlier needs of this run + this need - supply, 0, this need)

Food on hand (or with a substitute on hand) needs nothing; "ignore shopping" food is never added.
Substitutes in stock don't reduce the amount (roadmap item 3).
"""
from collections import defaultdict
from decimal import Decimal

from django.db.models import Q

from cookbook.helper.food_availability_helper import onhand_q, substitute_available_q
from cookbook.helper.permission_helper import get_household_user_ids
from cookbook.helper.unit_conversion_helper import UnitConversionHelper
from cookbook.models import Food, Ingredient, InventoryEntry, ShoppingListEntry, ShoppingListRecipe

ONHAND = 'onhand'
IGNORED = 'ignored'
ENOUGH = 'enough'
PARTIAL = 'partial'
MISSING = 'missing'
UNKNOWN = 'unknown'
STATUSES = (ONHAND, IGNORED, ENOUGH, PARTIAL, MISSING, UNKNOWN)

TOLERANCE = Decimal('0.005')
PRECISION = Decimal('0.000001')


class _Converter:
    """Linear unit conversion factors per (food, from unit, to unit), cached."""

    def __init__(self, space):
        self._uch = UnitConversionHelper(space)
        self._factors = {}

    def convert(self, amount, unit, food, target_unit):
        """``amount`` of ``unit`` expressed in ``target_unit``, or None if not convertible."""
        if (unit.id if unit else None) == (target_unit.id if target_unit else None):
            return Decimal(amount)
        if unit is None or target_unit is None:
            return None
        key = (food.id, unit.id, target_unit.id)
        if key not in self._factors:
            factor = None
            for c in self._uch.get_conversions(Ingredient(amount=Decimal(1), unit=unit, food=food, space=food.space)):
                if c.unit is not None and c.unit.id == target_unit.id:
                    factor = Decimal(c.amount)
                    break
            self._factors[key] = factor
        factor = self._factors[key]
        return None if factor is None else (Decimal(amount) * factor).quantize(PRECISION)


class ShoppingAllocation:
    """Calculates what to buy for a list of (ingredient, factor) items of one household."""

    def __init__(self, user_space, exclude_shopping_list_recipe=None):
        self.user_space = user_space
        self.space = getattr(user_space, 'space', None)
        self.household = getattr(user_space, 'household', None)
        self.users = get_household_user_ids(user_space)
        self.exclude_slr_id = getattr(exclude_shopping_list_recipe, 'id', exclude_shopping_list_recipe)
        self._converter = _Converter(self.space) if self.space else None

    # ------------------------------------------------------------------ loading

    def _load(self, foods):
        food_ids = [f.id for f in foods]
        self.onhand = set()
        self.stock = defaultdict(list)  # food id -> [(amount, unit)]
        self.on_list = defaultdict(list)  # food id -> [(amount, unit)]
        self.claimed = defaultdict(list)  # food id -> [(amount, unit)]
        if not self.users:
            return

        onhand_foods = Food.objects.filter(onhand_q(self.users))
        self.onhand = set(Food.objects.filter(id__in=food_ids).filter(Q(pk__in=onhand_foods) | substitute_available_q(onhand_foods)).values_list('id', flat=True))

        if self.household is not None:
            for e in InventoryEntry.objects.filter(amount__gt=0, inventory_location__household=self.household, food_id__in=food_ids).select_related('unit'):
                self.stock[e.food_id].append((e.amount, e.unit))

        open_entries = ShoppingListEntry.objects.filter(space=self.space, checked=False, created_by__in=self.users)
        if self.exclude_slr_id:
            open_entries = open_entries.exclude(list_recipe_id=self.exclude_slr_id)
        for e in open_entries.filter(food_id__in=food_ids).select_related('unit'):
            self.on_list[e.food_id].append((e.amount, e.unit))

        # recipes on the shopping list that are still open claim their full needs, also the ones covered by stock
        open_recipes = (ShoppingListRecipe.objects.filter(space=self.space, recipe__isnull=False, entries__checked=False, entries__created_by__in=self.users)
                        .exclude(id=self.exclude_slr_id or 0).select_related('recipe').distinct())
        for slr in open_recipes:
            factor = Decimal(slr.servings) / Decimal(slr.recipe.servings or 1)
            ingredients = Ingredient.objects.filter(
                Q(step__recipe=slr.recipe) | Q(id__in=slr.entries.values('ingredient')), food_id__in=food_ids, is_header=False,
            ).select_related('unit').distinct()
            for i in ingredients:
                self.claimed[i.food_id].append((Decimal(i.amount) * factor, i.unit))

    # ------------------------------------------------------------------ allocation

    def _sum(self, parts, food, unit):
        """(converted total, True if something could not be converted)"""
        total, unconvertible = Decimal(0), False
        for amount, from_unit in parts:
            converted = self._converter.convert(amount, from_unit, food, unit)
            if converted is None:
                unconvertible = True
            else:
                total += converted
        return total, unconvertible

    def allocate(self, items):
        """``items``: list of (ingredient, factor) in the order they are added. Returns one result dict per item."""
        foods = {i.food.id: i.food for i, _ in items if i.food is not None}
        self._load(list(foods.values()))
        earlier = defaultdict(list)
        results = []
        for ingredient, factor in items:
            results.append(self._allocate_one(ingredient, Decimal(factor), earlier))
        return results

    def _allocate_one(self, ingredient, factor, earlier):
        food, unit = ingredient.food, ingredient.unit
        needed = Decimal(ingredient.amount or 0) * factor
        result = {'ingredient_id': ingredient.id, 'food_id': getattr(food, 'id', None), 'status': MISSING, 'needed_amount': needed,
                  'stock_amount': Decimal(0), 'on_list_amount': Decimal(0), 'claimed_amount': Decimal(0), 'to_buy_amount': needed}
        if food is None or ingredient.is_header:
            result.update(status=IGNORED, to_buy_amount=Decimal(0))
            return result
        if food.ignore_shopping:
            result.update(status=IGNORED, to_buy_amount=Decimal(0))
            return result
        if food.id in self.onhand:
            result.update(status=ONHAND, to_buy_amount=Decimal(0))
            return result

        stock, stock_unconvertible = self._sum(self.stock[food.id], food, unit)
        on_list, _ = self._sum(self.on_list[food.id], food, unit)
        claimed, _ = self._sum(self.claimed[food.id] + earlier[food.id], food, unit)
        result.update(stock_amount=stock, on_list_amount=on_list, claimed_amount=claimed)
        earlier[food.id].append((needed, unit))

        # no amount ("salt to taste"): buy it only if there is nothing at all
        if ingredient.no_amount or needed == 0:
            has_any = bool(self.stock[food.id] or self.on_list[food.id])
            result.update(status=ENOUGH if has_any else MISSING, to_buy_amount=Decimal(0))
            return result

        to_buy = min(max(claimed + needed - stock - on_list, Decimal(0)), needed)
        if to_buy <= needed * TOLERANCE:
            result.update(status=ENOUGH, to_buy_amount=Decimal(0))
        elif to_buy < needed * (1 - TOLERANCE):
            result.update(status=PARTIAL, to_buy_amount=to_buy)
        elif stock_unconvertible and stock == 0:
            result.update(status=UNKNOWN, to_buy_amount=needed)
        else:
            result.update(status=MISSING, to_buy_amount=needed)
        return result


def recipe_items(recipe, factor):
    """(ingredient, factor) items of a recipe in display order (own steps only, like the shopping editor)."""
    ingredients = (Ingredient.objects.filter(step__recipe=recipe, is_header=False, food__isnull=False)
                   .select_related('food', 'food__space', 'unit').order_by('step__order', 'order', 'id'))
    return [(i, factor) for i in ingredients]
