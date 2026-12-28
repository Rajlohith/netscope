<script setup>
import { computed, ref } from 'vue'

const props = defineProps({
  modelValue: { type: String, default: '' },
  id: { type: String, required: true },
  label: { type: String, required: true },
  type: { type: String, default: 'text' },
  autocomplete: { type: String, default: '' },
  error: { type: String, default: '' },
  hint: { type: String, default: '' },
  required: { type: Boolean, default: true },
  passwordToggle: { type: Boolean, default: false },
})
defineEmits(['update:modelValue'])

const showPassword = ref(false)
const isPasswordField = computed(() => props.type === 'password' && props.passwordToggle)
const inputType = computed(() => (isPasswordField.value && showPassword.value ? 'text' : props.type))

const describedBy = computed(() => {
  const ids = []
  if (props.error) ids.push(`${props.id}-error`)
  if (props.hint) ids.push(`${props.id}-hint`)
  return ids.join(' ') || undefined
})
</script>

<template>
  <div>
    <label :for="id" class="block text-sm font-medium text-slate-700">{{ label }}</label>
    <div class="relative mt-1">
      <input
        :id="id"
        :name="id"
        :type="inputType"
        :value="modelValue"
        :autocomplete="autocomplete || undefined"
        :required="required"
        :aria-invalid="error ? 'true' : undefined"
        :aria-describedby="describedBy"
        class="field"
        :class="isPasswordField ? 'pr-16' : ''"
        @input="$emit('update:modelValue', $event.target.value)"
      />
      <button
        v-if="isPasswordField"
        type="button"
        :data-testid="`${id}-toggle`"
        :aria-label="showPassword ? 'Hide password' : 'Show password'"
        :aria-pressed="showPassword"
        class="absolute inset-y-0 right-0 flex items-center px-3 text-xs font-medium text-slate-600 hover:text-slate-900 focus:outline-none focus:ring-2 focus:ring-inset focus:ring-blue-500 rounded-r-md"
        @click="showPassword = !showPassword"
      >
        {{ showPassword ? 'Hide' : 'Show' }}
      </button>
    </div>
    <p v-if="hint && !error" :id="`${id}-hint`" class="mt-1 text-xs text-slate-500">{{ hint }}</p>
    <p v-if="error" :id="`${id}-error`" class="mt-1 text-sm text-red-700">{{ error }}</p>
  </div>
</template>
