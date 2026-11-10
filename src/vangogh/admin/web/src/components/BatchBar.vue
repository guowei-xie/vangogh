<template>
  <div class="bottom-bar">
    <transition name="el-fade-in">
      <div v-if="count > 0" class="batch-bar">
        <span>已选 {{ count }} 项</span>
        <slot />
        <el-button link size="small" :disabled="disabled" @click="$emit('clear')">取消选择</el-button>
      </div>
    </transition>
    <div class="pager">
      <slot name="pager" />
    </div>
  </div>
</template>

<script setup lang="ts">
/** 列表底栏：左侧多选后浮出的批量操作条（默认插槽放批量按钮，末尾固定「取消选择」），右侧 #pager 放分页。 */
defineProps<{ count: number; disabled?: boolean }>()
defineEmits<{ (e: 'clear'): void }>()
</script>

<style scoped>
.bottom-bar {
  display: flex;
  align-items: center;
  margin-top: var(--ht-space-3);
  gap: var(--ht-space-3);
  flex-wrap: wrap;
}
/* 未选中时批量条不渲染，分页仍靠右 */
.pager {
  margin-left: auto;
}
.batch-bar {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
  background: var(--ht-status-primary-bg);
  border: 1px solid var(--ht-status-primary);
  border-radius: var(--ht-radius-md);
  padding: 6px var(--ht-space-3);
  color: var(--ht-text-strong);
  font-size: var(--ht-font-size-sm);
}
</style>
