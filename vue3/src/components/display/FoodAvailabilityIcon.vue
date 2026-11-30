<template>
    <span v-if="state" class="d-print-none text-no-wrap">
        <!-- the tooltip wraps the icon: font awesome class icons don't render children, so a nested tooltip would never mount -->
        <v-tooltip location="start" open-on-click :text="text" @update:model-value="(open: boolean) => { if (open) loadSubstituteNames() }">
            <template #activator="{props: activator}">
                <!-- click.stop: tapping the icon shows the text (touch devices) instead of checking the surrounding row -->
                <v-icon v-bind="activator" :icon="state.icon" :color="state.color" size="x-small" :aria-label="text" @click.stop=""></v-icon>
            </template>
        </v-tooltip>
        <span v-if="showLabel" class="text-caption text-medium-emphasis ms-1">{{ text }}</span>
    </span>
</template>

<script setup lang="ts">
import {computed, onMounted, PropType, ref, watch} from "vue";
import {useI18n} from "vue-i18n";
import {Food, Ingredient} from "@/openapi";
import {foodAvailability, loadFoodAvailability} from "@/utils/model_utils.ts";
import {formatAvailabilityAmount, useIngredientAvailability} from "@/composables/useRecipeAvailability.ts";

/**
 * Shows whether the household has a food.
 * With an ``ingredient`` inside a recipe view, the amount-aware result of the recipe availability check is used
 * (enough / substitute / combined / partial / unknown). Otherwise it falls back to the simple flags
 * (on hand -> substitute on hand -> in stock -> substitute in stock), see foodAvailability.
 */
const props = defineProps({
    food: {type: Object as PropType<Food | null | undefined>, required: false},
    /** ingredient the icon belongs to; enables amounts when the recipe view provides availability results */
    ingredient: {type: Object as PropType<Ingredient | null | undefined>, required: false},
    /** also show the text next to the icon, not only as tooltip (loads substitute names right away) */
    showLabel: {type: Boolean, default: false},
})

const {t} = useI18n()

const ONHAND_COLOR = 'success'
const STOCK_COLOR = 'info'

const FLAG_STATES = {
    onhand: {icon: 'fa-solid fa-circle-check', color: ONHAND_COLOR, label: 'AlwaysOnHand', namedLabel: ''},
    substitute_onhand: {icon: 'fa-solid fa-right-left', color: ONHAND_COLOR, label: 'SubstituteOnHand', namedLabel: 'SubstituteOnHandNamed'},
    in_stock: {icon: 'fa-solid fa-box', color: STOCK_COLOR, label: 'InStock', namedLabel: ''},
    substitute_in_stock: {icon: 'fa-solid fa-right-left', color: STOCK_COLOR, label: 'SubstituteInStock', namedLabel: 'SubstituteInStockNamed'},
}

const availabilityResults = useIngredientAvailability()
/** amount-aware result for this ingredient, if the recipe view provided one */
const detail = computed(() => props.ingredient?.id ? availabilityResults.value.get(props.ingredient.id) : undefined)

const flagAvailability = computed(() => foodAvailability(props.food))

/** names of the substitutes that cause the current flag state, once loaded */
const substituteNames = ref<string[]>([])

const state = computed(() => {
    const d = detail.value
    if (d) {
        const onhand = props.food?.foodOnhand === true
        switch (d.status) {
            case 'enough':
                return onhand ? {icon: 'fa-solid fa-circle-check', color: ONHAND_COLOR} : {icon: 'fa-solid fa-box', color: STOCK_COLOR}
            case 'substitute':
                return {icon: 'fa-solid fa-right-left', color: d.substitutes.some(s => s.onhand) ? ONHAND_COLOR : STOCK_COLOR}
            case 'combined':
                return {icon: 'fa-solid fa-boxes-stacked', color: STOCK_COLOR}
            case 'partial':
                return {icon: 'fa-solid fa-box-open', color: 'warning'}
            case 'unknown':
                return {icon: 'fa-solid fa-circle-question', color: 'grey'}
            default:
                return null
        }
    }
    return flagAvailability.value ? FLAG_STATES[flagAvailability.value] : null
})

const text = computed(() => {
    const d = detail.value
    if (d) {
        return detailText(d) + (d.expired ? ' ' + t('AvailExpired') : '')
    }
    if (!flagAvailability.value) {
        return ''
    }
    const s = FLAG_STATES[flagAvailability.value]
    if (s.namedLabel && substituteNames.value.length > 0) {
        return t(s.namedLabel, {foods: substituteNames.value.join(', ')})
    }
    return t(s.label)
})

function detailText(d: NonNullable<typeof detail.value>) {
    const unit = props.ingredient?.unit
    const amount = (a: number | null | undefined) => formatAvailabilityAmount(a, unit)
    switch (d.status) {
        case 'enough':
            return props.food?.foodOnhand === true || d.ownAmount == null ? t('AlwaysOnHand') : t('AvailInStock', {amount: amount(d.ownAmount)})
        case 'substitute': {
            const onhand = d.substitutes.filter(s => s.onhand).map(s => s.name)
            if (onhand.length > 0) {
                return t('SubstituteOnHandNamed', {foods: onhand.join(', ')})
            }
            return t('SubstituteInStockNamed', {foods: d.substitutes.filter(s => s.amount).map(s => `${s.name} (${amount(s.amount)})`).join(', ')})
        }
        case 'combined': {
            const parts = d.ownAmount ? [amount(d.ownAmount)] : []
            d.substitutes.filter(s => s.amount).forEach(s => parts.push(`${s.name} ${amount(s.amount)}`))
            return t('AvailCombined', {parts: parts.join(' + ')})
        }
        case 'partial':
            return t('AvailPartial', {have: amount(d.neededAmount - (d.missingAmount ?? 0)), need: amount(d.neededAmount), missing: amount(d.missingAmount)})
        case 'unknown':
            return t('AvailUnknown', {unit: unit?.name ?? '–'})
        default:
            return ''
    }
}

function loadSubstituteNames() {
    const foodId = props.food?.id
    const kind = flagAvailability.value
    if (detail.value || !foodId || (kind != 'substitute_onhand' && kind != 'substitute_in_stock') || substituteNames.value.length > 0) {
        return
    }
    loadFoodAvailability(foodId).then(a => {
        substituteNames.value = a.substitutes.filter(s => kind == 'substitute_onhand' ? s.onhand : s.inStock).map(s => s.name)
    }).catch(() => {
        // keep the generic text, the names are only a nice-to-have
    })
}

watch(() => props.food?.id, () => {
    substituteNames.value = []
    if (props.showLabel) {
        loadSubstituteNames()
    }
})

onMounted(() => {
    if (props.showLabel) {
        loadSubstituteNames()
    }
})
</script>
