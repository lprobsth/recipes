"""Buy only what's missing: shares the household's stock between recipes using stored reservations (plans 01b-02, 03-04).

Per food, in the unit of the ingredient being added:

- free stock   = household stock - active reservations of the household - stock used earlier in this run
- free on list = open (unchecked) shopping entries of the household - list amounts used earlier in this run
- an ingredient takes its own free stock first (that part gets reserved), then free list amounts,
  then (only if chosen) a substitute's free stock (reserved too); the rest has to be bought.

Food on hand (or with a substitute on hand) needs nothing; "ignore shopping" food is never added.
"""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone

from cookbook.helper.food_availability_helper import onhand_q, substitute_available_q, substitute_rules
from cookbook.helper.permission_helper import get_household_user_ids
from cookbook.helper.unit_conversion_helper import UnitConversionHelper
from cookbook.models import Food, Ingredient, InventoryEntry, ShoppingListEntry, StockReservation

ONHAND = 'onhand'
IGNORED = 'ignored'
ENOUGH = 'enough'
PARTIAL = 'partial'
MISSING = 'missing'
UNKNOWN = 'unknown'
STATUSES = (ONHAND, IGNORED, ENOUGH, PARTIAL, MISSING, UNKNOWN)

TOLERANCE = Decimal('0.005')
PRECISION = Decimal('0.000001')
RESERVATION_DAYS = 14


class Converter:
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


def active_reservations(space, users):
    """Reservations of these users that still count today."""
    return StockReservation.objects.filter(space=space, created_by__in=users, released_at__isnull=True, expires__gte=timezone.localdate())


def reservation_expiry(mealplan=None):
    if mealplan is not None:
        return timezone.localtime(mealplan.to_date).date() + timedelta(days=1)
    return timezone.localdate() + timedelta(days=RESERVATION_DAYS)


class ShoppingAllocation:
    """Calculates what to buy (and what to reserve) for a list of (ingredient, factor) items of one household."""

    def __init__(self, user_space, exclude_shopping_list_recipe=None):
        self.user_space = user_space
        self.space = getattr(user_space, 'space', None)
        self.household = getattr(user_space, 'household', None)
        self.users = get_household_user_ids(user_space)
        self.exclude_slr_id = getattr(exclude_shopping_list_recipe, 'id', exclude_shopping_list_recipe)
        self.converter = Converter(self.space) if self.space else None

    # ------------------------------------------------------------------ loading

    def _load(self, foods):
        food_ids = [f.id for f in foods]
        self.onhand = set()
        self.stock = defaultdict(list)  # food id -> [(amount, unit)]
        self.reserved = defaultdict(list)  # food id -> [(amount, unit)]
        self.on_list = defaultdict(list)  # food id -> [(amount, unit)]
        self.stock_foods = {}
        self.substitutes = {}
        if not self.users:
            return

        onhand_foods = Food.objects.filter(onhand_q(self.users))
        self.onhand = set(Food.objects.filter(id__in=food_ids).filter(Q(pk__in=onhand_foods) | substitute_available_q(onhand_foods)).values_list('id', flat=True))

        if self.household is not None:
            # all stocked foods, because any of them can be a substitute
            for e in InventoryEntry.objects.filter(amount__gt=0, inventory_location__household=self.household, food__isnull=False).select_related('unit', 'food', 'food__space'):
                self.stock[e.food_id].append((e.amount, e.unit))
                self.stock_foods[e.food_id] = e.food

        reservations = active_reservations(self.space, self.users)
        if self.exclude_slr_id:
            reservations = reservations.exclude(list_recipe_id=self.exclude_slr_id)
        for r in reservations.select_related('unit'):
            self.reserved[r.food_id].append((r.amount, r.unit))

        open_entries = ShoppingListEntry.objects.filter(space=self.space, checked=False, created_by__in=self.users, food_id__in=food_ids)
        if self.exclude_slr_id:
            open_entries = open_entries.exclude(list_recipe_id=self.exclude_slr_id)
        for e in open_entries.select_related('unit'):
            self.on_list[e.food_id].append((e.amount, e.unit))

        # substitutes in stock per needed food (same rules as the resolver, matched in Python)
        explicit = defaultdict(set)
        for from_id, to_id in Food.substitute.through.objects.filter(from_food__in=food_ids).values_list('from_food', 'to_food'):
            explicit[from_id].add(to_id)
        stocked = list(self.stock_foods.values())
        self.substitutes = {f.id: [s for s in stocked if s.id != f.id and substitute_rules(f, s, explicit[f.id])] for f in foods}

    # ------------------------------------------------------------------ helpers

    def _sum(self, parts, food, unit):
        """(converted total, True if something could not be converted)"""
        total, unconvertible = Decimal(0), False
        for amount, from_unit in parts:
            converted = self.converter.convert(amount, from_unit, food, unit)
            if converted is None:
                unconvertible = True
            else:
                total += converted
        return total, unconvertible

    def _free_stock(self, food, unit):
        stock, _ = self._sum(self.stock[food.id], food, unit)
        reserved, _ = self._sum(self.reserved[food.id] + self.run_stock[food.id], food, unit)
        return max(stock - reserved, Decimal(0)), reserved

    def _free_list(self, food, unit):
        on_list, _ = self._sum(self.on_list[food.id], food, unit)
        used, _ = self._sum(self.run_list[food.id], food, unit)
        return max(on_list - used, Decimal(0)), on_list

    # ------------------------------------------------------------------ allocation

    def allocate(self, items, substitutions=None):
        """``items``: list of (ingredient, factor) in the order they are added.
        ``substitutions``: {ingredient id: food id} of chosen substitutes. Returns one result dict per item."""
        foods = {i.food.id: i.food for i, _ in items if i.food is not None}
        self._load(list(foods.values()))
        self.run_stock = defaultdict(list)
        self.run_list = defaultdict(list)
        substitutions = substitutions or {}
        return [self._allocate_one(ingredient, Decimal(factor), substitutions.get(ingredient.id)) for ingredient, factor in items]

    def _allocate_one(self, ingredient, factor, chosen_substitute_id):
        food, unit = ingredient.food, ingredient.unit
        needed = Decimal(ingredient.amount or 0) * factor
        result = {'ingredient_id': ingredient.id, 'food_id': getattr(food, 'id', None), 'unit': unit, 'status': MISSING, 'needed_amount': needed,
                  'stock_amount': Decimal(0), 'reserved_amount': Decimal(0), 'on_list_amount': Decimal(0), 'to_buy_amount': needed,
                  'reserve_amount': Decimal(0), 'substitute': None, 'substitute_options': []}
        if food is None or ingredient.is_header or food.ignore_shopping:
            result.update(status=IGNORED, to_buy_amount=Decimal(0))
            return result
        if food.id in self.onhand:
            result.update(status=ONHAND, to_buy_amount=Decimal(0))
            return result

        stock, stock_unconvertible = self._sum(self.stock[food.id], food, unit)
        free_stock, reserved = self._free_stock(food, unit)
        free_list, on_list = self._free_list(food, unit)
        result.update(stock_amount=stock, reserved_amount=reserved, on_list_amount=on_list)

        # no amount ("salt to taste"): buy it only if there is nothing at all
        if ingredient.no_amount or needed == 0:
            has_any = bool(self.stock[food.id] or self.on_list[food.id])
            result.update(status=ENOUGH if has_any else MISSING, to_buy_amount=Decimal(0))
            return result

        reserve = min(needed, free_stock)
        rest = needed - reserve
        from_list = min(rest, free_list)
        rest -= from_list
        self.run_stock[food.id].append((reserve, unit))
        self.run_list[food.id].append((from_list, unit))
        result['reserve_amount'] = reserve

        for s in self.substitutes.get(food.id, []):
            s_free, _ = self._free_stock(s, unit)
            if s_free > 0:
                result['substitute_options'].append({'food_id': s.id, 'name': s.name, 'free_amount': s_free})
        chosen = next((o for o in result['substitute_options'] if o['food_id'] == chosen_substitute_id), None)
        if chosen and rest > needed * TOLERANCE:
            used = min(rest, chosen['free_amount'])
            rest -= used
            self.run_stock[chosen['food_id']].append((used, unit))
            result['substitute'] = {'food_id': chosen['food_id'], 'name': chosen['name'], 'amount': used}

        if rest <= needed * TOLERANCE:
            result.update(status=ENOUGH, to_buy_amount=Decimal(0))
        elif rest < needed * (1 - TOLERANCE):
            result.update(status=PARTIAL, to_buy_amount=rest)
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


def create_reservations(results, *, user, space, recipe, list_recipe=None, mealplan=None, skip_ingredients=()):
    """Stores the own-stock and substitute parts of allocation results as reservations."""
    expires = reservation_expiry(mealplan)
    ingredients = {i.id: i for i in Ingredient.objects.filter(id__in=[r['ingredient_id'] for r in results])}
    reservations = []
    for r in results:
        if r['ingredient_id'] in skip_ingredients or r['food_id'] is None:
            continue
        common = {'unit': r['unit'], 'ingredient': ingredients.get(r['ingredient_id']), 'recipe': recipe, 'list_recipe': list_recipe,
                  'mealplan': mealplan, 'expires': expires, 'created_by': user, 'space': space}
        if r['reserve_amount'] > 0:
            reservations.append(StockReservation(food_id=r['food_id'], amount=r['reserve_amount'], **common))
        if r['substitute'] and r['substitute']['amount'] > 0:
            reservations.append(StockReservation(food_id=r['substitute']['food_id'], amount=r['substitute']['amount'], **common))
    StockReservation.objects.bulk_create(reservations)
    return reservations
