<template>
  <el-input
    class="ht-plain-textarea"
    type="textarea"
    :model-value="modelValue"
    :placeholder="placeholder"
    :autosize="{ minRows, maxRows }"
    resize="vertical"
    spellcheck="false"
    @update:model-value="(v: string) => $emit('update:modelValue', v)"
  />
</template>

<script setup lang="ts">
withDefaults(
  defineProps<{
    modelValue: string
    minRows?: number
    maxRows?: number
    placeholder?: string
  }>(),
  { minRows: 6, maxRows: 24, placeholder: '' },
)

defineEmits<{
  (e: 'update:modelValue', v: string): void
}>()
</script>

<style scoped>
.ht-plain-textarea :deep(.el-textarea__inner) {
  font-family: var(--ht-font-mono);
  font-size: var(--ht-font-size-sm);
  line-height: 1.55;
  tab-size: 2;
}
</style>
