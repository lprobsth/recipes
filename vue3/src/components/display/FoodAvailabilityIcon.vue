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
import {Food} from "@/openapi";
import {foodAvailability, loadFoodAvailability} from "@/utils/model_utils.ts";

/**
 * Shows whether the household has a food (see foodAvailability for the order of states).
 * For substitute states the names of the available substitutes are loaded on demand.
 */
const props = defineProps({
    food: {type: Object as PropType<Food | null | undefined>, required: false},
    /** also show the text next to the icon, not only as tooltip (loads substitute names right away) */
    showLabel: {type: Boolean, default: false},
})

const {t} = useI18n()

const ONHAND_COLOR = 'success'
const STOCK_COLOR = 'info'

const STATES = {
    onhand: {icon: 'fa-solid fa-circle-check', color: ONHAND_COLOR, label: 'AlwaysOnHand', namedLabel: ''},
    substitute_onhand: {icon: 'fa-solid fa-right-left', color: ONHAND_COLOR, label: 'SubstituteOnHand', namedLabel: 'SubstituteOnHandNamed'},
    in_stock: {icon: 'fa-solid fa-box', color: STOCK_COLOR, label: 'InStock', namedLabel: ''},
    substitute_in_stock: {icon: 'fa-solid fa-right-left', color: STOCK_COLOR, label: 'SubstituteInStock', namedLabel: 'SubstituteInStockNamed'},
}

const availability = computed(() => foodAvailability(props.food))
const state = computed(() => availability.value ? STATES[availability.value] : null)

/** names of the substitutes that cause the current state, once loaded */
const substituteNames = ref<string[]>([])

const text = computed(() => {
    if (!state.value) {
        return ''
    }
    if (state.value.namedLabel && substituteNames.value.length > 0) {
        return t(state.value.namedLabel, {foods: substituteNames.value.join(', ')})
    }
    return t(state.value.label)
})

function loadSubstituteNames() {
    const foodId = props.food?.id
    const kind = availability.value
    if (!foodId || (kind != 'substitute_onhand' && kind != 'substitute_in_stock') || substituteNames.value.length > 0) {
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
