<template>
    <span v-if="state" class="d-print-none text-no-wrap">
        <!-- the tooltip wraps the icon: font awesome class icons don't render children, so a nested tooltip would never mount -->
        <v-tooltip location="start" open-on-click :text="$t(state.label)">
            <template #activator="{props: activator}">
                <!-- click.stop: tapping the icon shows the text (touch devices) instead of checking the surrounding row -->
                <v-icon v-bind="activator" :icon="state.icon" :color="state.color" size="x-small" :aria-label="$t(state.label)" @click.stop=""></v-icon>
            </template>
        </v-tooltip>
        <span v-if="showLabel" class="text-caption text-medium-emphasis ms-1">{{ $t(state.label) }}</span>
    </span>
</template>

<script setup lang="ts">
import {computed, PropType} from "vue";
import {Food} from "@/openapi";
import {foodAvailability} from "@/utils/model_utils.ts";

/**
 * Shows whether the household has a food (see foodAvailability for the order of states).
 */
const props = defineProps({
    food: {type: Object as PropType<Food | null | undefined>, required: false},
    /** also show the text next to the icon, not only as tooltip */
    showLabel: {type: Boolean, default: false},
})

const ONHAND_COLOR = 'success'
const STOCK_COLOR = 'info'

const STATES = {
    onhand: {icon: 'fa-solid fa-circle-check', color: ONHAND_COLOR, label: 'AlwaysOnHand'},
    substitute_onhand: {icon: 'fa-solid fa-right-left', color: ONHAND_COLOR, label: 'SubstituteOnHand'},
    in_stock: {icon: 'fa-solid fa-box', color: STOCK_COLOR, label: 'InStock'},
    substitute_in_stock: {icon: 'fa-solid fa-right-left', color: STOCK_COLOR, label: 'SubstituteInStock'},
}

const state = computed(() => {
    const a = foodAvailability(props.food)
    return a ? STATES[a] : null
})
</script>
