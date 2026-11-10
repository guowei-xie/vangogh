<template>
  <el-alert
    v-for="note in notes"
    :key="note.text"
    class="lens-note"
    :type="note.level"
    :title="note.text"
    show-icon
    closable
  />
</template>

<script setup lang="ts">
/**
 * 口径提示条。由后端下发文案——埋点何时生效是后端的事实，前端抄一份的下场是：
 * 第二次埋点扩容时没有任何机制提醒它更新那句话。
 *
 * 成组件是因为三个视角页各自抄过一遍（含各自的 scoped `.lens-note` 间距）。
 */
import type { Note } from '../api/analytics'

defineProps<{ notes: Note[] }>()
</script>

<style scoped>
.lens-note {
  margin-bottom: 8px;
}
</style>
