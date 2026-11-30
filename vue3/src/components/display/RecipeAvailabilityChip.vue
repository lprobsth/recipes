<template>
    <v-tooltip v-if="visible" location="bottom" open-on-click :text="breakdown">
        <template #activator="{props: activator}">
            <v-chip v-bind="{...activator, ...$attrs}" :size="compact ? 'x-small' : 'small'" label variant="outlined" :color="color" prepend-icon="fa-solid fa-box"
                    class="d-print-none" @click.stop.prevent="">
                <template v-if="compact">{{ summary!.available }}/{{ summary!.total }}</template>
                <template v-else>{{ $t('AvailSummary', {available: summary!.available, total: summary!.total}) }}</template>
            </v-chip>
        </template>
    </v-tooltip>
</template>

<script setup lang="ts">
import {computed, PropType} from "vue";
import {useI18n} from "vue-i18n";
import {RecipeAvailabilitySummary} from "@/openapi";

/**
 * "5 of 7 available" for a recipe (summary of the amount-aware availability check).
 * Hidden when nothing is available, so households without stock don't see a chip everywhere.
 */
// classes from the parent belong on the chip, not on the tooltip (which has no element of its own)
defineOptions({inheritAttrs: false})

const props = defineProps({
    summary: {type: Object as PropType<RecipeAvailabilitySummary | null | undefined>, required: false},
    /** short form "5/7" for recipe cards */
    compact: {type: Boolean, default: false},
})

const {t} = useI18n()

const visible = computed(() => !!props.summary && props.summary.total > 0 && props.summary.available > 0)
const color = computed(() => props.summary && props.summary.available == props.summary.total ? 'success' : 'warning')

const breakdown = computed(() => {
    const s = props.summary
    if (!s) {
        return ''
    }
    return (['enough', 'substitute', 'combined', 'partial', 'unknown', 'missing'] as const)
        .filter(k => s[k] > 0)
        .map(k => `${t('AvailStatus_' + k)}: ${s[k]}`)
        .join(', ')
})
</script>
