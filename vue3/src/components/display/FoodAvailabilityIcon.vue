<template>
    <!-- click.stop: tapping the icon shows the text (touch devices) instead of checking the ingredient row -->
    <v-icon v-if="state" :icon="state.icon" :color="state.color" size="x-small" class="d-print-none" :aria-label="$t(state.label)" @click.stop="">
        <v-tooltip activator="parent" location="start" open-on-click>{{ $t(state.label) }}</v-tooltip>
    </v-icon>
</template>

<script setup lang="ts">
import {computed, PropType} from "vue";
import {Food} from "@/openapi";

/**
 * Shows whether the household has a food, in this order (first match wins):
 * on hand -> substitute on hand -> in stock -> substitute in stock -> nothing.
 * "On hand" = always there (flag), "in stock" = inventory amount > 0.
 * Ignored foods (ignore shopping) show nothing.
 */
const props = defineProps({
    food: {type: Object as PropType<Food | null | undefined>, required: false},
})

const ONHAND_COLOR = 'success'
const STOCK_COLOR = 'info'

const state = computed(() => {
    const f = props.food
    if (!f || f.ignoreShopping) {
        return null
    }
    // the API returns [] instead of false for anonymous users (share links), so compare strictly
    if (f.foodOnhand === true) {
        return {icon: 'fa-solid fa-circle-check', color: ONHAND_COLOR, label: 'AlwaysOnHand'}
    }
    if (f.substituteOnhand === true) {
        return {icon: 'fa-solid fa-right-left', color: ONHAND_COLOR, label: 'SubstituteOnHand'}
    }
    if (f.foodInStock === true) {
        return {icon: 'fa-solid fa-box', color: STOCK_COLOR, label: 'InStock'}
    }
    if (f.substituteInStock === true) {
        return {icon: 'fa-solid fa-right-left', color: STOCK_COLOR, label: 'SubstituteInStock'}
    }
    return null
})
</script>
