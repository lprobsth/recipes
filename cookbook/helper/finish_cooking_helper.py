"""Finish cooking a recipe (plan 03-04): book the used ingredients out of the pantry and end the recipe's reservations.

- Used ingredients (ticked in the recipe view) are booked out for the chosen servings: first from the stock reserved for
  this recipe (including a chosen substitute), then from other stock of the food, entries expiring first.
  Never more than there is; what can't be converted into an entry's unit is skipped.
- Unused ingredients are not booked.
- The reservations of this cooking end: those of today's meal plan for the recipe, otherwise the oldest active ones.
"""
from collections import defaultdict
from decimal import Decimal

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.translation import gettext as _

from cookbook.helper.permission_helper import get_household_user_ids
from cookbook.helper.shopping_allocation_helper import Converter, PRECISION, active_reservations, recipe_items
from cookbook.models import CookLog, InventoryEntry, InventoryLog


class FinishCooking:

    def __init__(self, request, recipe, servings=None):
        self.request = request
        self.recipe = recipe
        self.user_space = getattr(request, 'user_space', None)
        self.space = request.space
        self.household = getattr(self.user_space, 'household', None)
        self.users = get_household_user_ids(self.user_space)
        self.servings = Decimal(str(servings)) if servings else Decimal(recipe.servings or 1)
        self.factor = self.servings / Decimal(recipe.servings or 1)
        self.converter = Converter(self.space)

    # ------------------------------------------------------------------ which reservations end

    def reservations(self):
        """Reservations that end with this cooking: today's meal plan for the recipe, otherwise the oldest active group."""
        if not self.users:
            return []
        active = list(active_reservations(self.space, self.users).filter(recipe=self.recipe).select_related('mealplan', 'food', 'unit', 'list_recipe'))
        if not active:
            return []
        today = timezone.localdate()
        todays = [r for r in active if r.mealplan and timezone.localtime(r.mealplan.from_date).date() <= today <= timezone.localtime(r.mealplan.to_date).date()]
        if todays:
            key = (todays[0].list_recipe_id, todays[0].mealplan_id)
        else:
            key = (active[0].list_recipe_id, active[0].mealplan_id)  # ordered by created_at
        return [r for r in active if (r.list_recipe_id, r.mealplan_id) == key]

    # ------------------------------------------------------------------ booking plan

    def _entries(self):
        if self.household is None:
            return defaultdict(list)
        entries = defaultdict(list)
        qs = (InventoryEntry.objects.filter(amount__gt=0, inventory_location__household=self.household, space=self.space, food__isnull=False)
              .select_related('unit', 'food', 'food__space', 'inventory_location').order_by(F('expires').asc(nulls_last=True), 'created_at'))
        for e in qs:
            entries[e.food_id].append(e)
        return entries

    def _take(self, entries, remaining_by_entry, food, amount, unit, ingredient_id, bookings):
        """Books up to ``amount`` (in ``unit``) of ``food`` from its entries; returns the amount that was booked (in ``unit``)."""
        booked = Decimal(0)
        for e in entries.get(food.id, []):
            if amount - booked <= 0:
                break
            left = remaining_by_entry.get(e.id, e.amount)
            if left <= 0:
                continue
            available = self.converter.convert(left, e.unit, food, unit)
            if available is None or available <= 0:
                continue
            take = min(amount - booked, available)
            in_entry_unit = self.converter.convert(take, unit, food, e.unit)
            if in_entry_unit is None:
                continue
            in_entry_unit = min(in_entry_unit, left)
            remaining_by_entry[e.id] = (left - in_entry_unit).quantize(PRECISION)
            booked += take
            bookings.append({'ingredient_id': ingredient_id, 'entry': e, 'food_id': food.id, 'food_name': food.name, 'amount': in_entry_unit,
                             'unit': e.unit, 'inventory_location': e.inventory_location.name})
        return booked

    def plan(self, used_ingredient_ids):
        """(bookings, reservations, missing) for the used ingredients; nothing is changed."""
        used = set(used_ingredient_ids)
        reservations = self.reservations()
        reserved_by_ingredient = defaultdict(list)
        for r in reservations:
            if r.ingredient_id:
                reserved_by_ingredient[r.ingredient_id].append(r)
        entries = self._entries()
        remaining_by_entry = {}
        bookings, missing = [], []
        for ingredient, factor in recipe_items(self.recipe, self.factor):
            if ingredient.id not in used or ingredient.no_amount or not ingredient.amount:
                continue
            needed = Decimal(ingredient.amount) * factor
            rest = needed
            # reserved stock first (own food or chosen substitute), in the reserved amounts
            for r in reserved_by_ingredient.get(ingredient.id, []):
                if rest <= 0:
                    break
                amount = self.converter.convert(r.amount, r.unit, r.food, ingredient.unit)
                if amount:
                    rest -= self._take(entries, remaining_by_entry, r.food, min(rest, amount), ingredient.unit, ingredient.id, bookings)
            # then any other stock of the food itself
            if rest > 0:
                rest -= self._take(entries, remaining_by_entry, ingredient.food, rest, ingredient.unit, ingredient.id, bookings)
            if rest > needed * Decimal('0.005'):
                missing.append({'ingredient_id': ingredient.id, 'food_id': ingredient.food.id, 'food_name': ingredient.food.name,
                                'amount': rest, 'unit': ingredient.unit})
        return bookings, reservations, missing

    # ------------------------------------------------------------------ apply

    @transaction.atomic
    def apply(self, used_ingredient_ids, cook_log=None):
        bookings, reservations, missing = self.plan(used_ingredient_ids)
        note = _('Recipe cooked: {recipe}').format(recipe=self.recipe.name)[:256]
        for b in bookings:
            entry = InventoryEntry.objects.select_for_update().get(pk=b['entry'].pk)
            old_amount = entry.amount
            entry.amount = max(old_amount - b['amount'], Decimal(0))
            entry.save(update_fields=['amount', 'updated_at'])
            InventoryLog.objects.create(space=self.space, entry=entry, booking_type=InventoryLog.B_REMOVE, old_amount=old_amount, new_amount=entry.amount,
                                        old_inventory_location=entry.inventory_location, new_inventory_location=entry.inventory_location, note=note)
        now = timezone.now()
        for r in reservations:
            r.released_at = now
            r.save(update_fields=['released_at'])
        if cook_log is not None:
            CookLog.objects.create(recipe=self.recipe, servings=self.servings, rating=cook_log.get('rating'), comment=cook_log.get('comment') or None,
                                   created_by=self.request.user, space=self.space)
        return bookings, reservations, missing
