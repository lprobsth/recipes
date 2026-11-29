<template>
    <div>
        <p class="text-body-2 mb-1">
            <template v-if="availability?.onhand">
                <v-icon icon="fa-solid fa-circle-check" color="success" size="x-small" class="me-1"></v-icon>
                {{ $t('AlwaysOnHand') }}
            </template>
            <template v-if="availability && availability.inStockEntries > 0">
                <v-icon icon="fa-solid fa-box" color="info" size="x-small" class="me-1" :class="{'ms-3': availability.onhand}"></v-icon>
                {{ $t('InStockEntries', {count: availability.inStockEntries}) }}
            </template>
            <span v-if="availability && !availability.onhand && availability.inStockEntries == 0" class="text-medium-emphasis">{{ $t('NotInStock') }}</span>
            <router-link v-if="foodId" :to="{name: 'PantryPage', query: {food: foodId}}" class="ms-3">{{ $t('Pantry') }}</router-link>
        </p>

        <v-label class="mt-3">{{ $t('EffectiveSubstitutes') }}</v-label>
        <v-progress-linear v-if="loading" indeterminate></v-progress-linear>
        <v-list density="compact" v-if="availability && availability.substitutes.length > 0" class="py-0">
            <v-list-item v-for="s in availability.substitutes" :key="s.id" :to="{name: 'ModelEditPage', params: {model: 'Food', id: s.id}}" class="px-1">
                <v-list-item-title>
                    {{ s.name }}
                    <v-chip v-for="r in s.rules" :key="r" size="x-small" class="ms-1" label>{{ $t('SubstituteRule_' + r) }}</v-chip>
                </v-list-item-title>
                <template #append>
                    <v-icon v-if="s.onhand" icon="fa-solid fa-circle-check" color="success" size="x-small" :title="$t('AlwaysOnHand')"></v-icon>
                    <v-icon v-else-if="s.inStock" icon="fa-solid fa-box" color="info" size="x-small" :title="$t('InStock')"></v-icon>
                </template>
            </v-list-item>
        </v-list>
        <p v-else-if="availability" class="text-body-2 text-medium-emphasis">{{ $t('NoSubstitutes') }}</p>
        <p class="text-caption text-medium-emphasis">{{ $t('EffectiveSubstitutesHelp') }}</p>
    </div>
</template>

<script setup lang="ts">
import {onMounted, ref, watch} from "vue";
import {FoodAvailability} from "@/openapi";
import {loadFoodAvailability} from "@/utils/model_utils.ts";
import {ErrorMessageType, useMessageStore} from "@/stores/MessageStore";

/**
 * Read-only overview for the food editor: own availability and the foods that count as substitutes,
 * resolved by the server from the explicit list and the sibling/children settings (saved state).
 */
const props = defineProps({
    foodId: {type: Number, required: true},
    /** true while the editor has unsaved changes; the preview reloads once they are saved */
    unsavedChanges: {type: Boolean, default: false},
})

const availability = ref<FoodAvailability | null>(null)
const loading = ref(false)

function load(force: boolean = false) {
    loading.value = true
    loadFoodAvailability(props.foodId, force).then(a => {
        availability.value = a
    }).catch(err => {
        useMessageStore().addError(ErrorMessageType.FETCH_ERROR, err)
    }).finally(() => {
        loading.value = false
    })
}

watch(() => props.foodId, () => load())
watch(() => props.unsavedChanges, (now, before) => {
    if (before && !now) {
        load(true)
    }
})

onMounted(() => load())
</script>
