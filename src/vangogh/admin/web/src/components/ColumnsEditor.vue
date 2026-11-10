<template>
  <div class="columns-editor">
    <div class="columns-editor__toolbar">
      <el-segmented v-model="mode" :options="modeOptions" size="small" />
      <div class="columns-editor__spacer" />
      <el-button
        v-if="mode === 'table'"
        :icon="Plus"
        size="small"
        type="primary"
        @click="addRow"
      >
        新增列
      </el-button>
      <span v-if="mode === 'table'" class="columns-editor__counter">
        共 {{ rows.length }} 列
      </span>
    </div>

    <el-table
      v-if="mode === 'table'"
      :data="rows"
      size="small"
      border
      class="columns-editor__table"
      empty-text="暂无列，点击右上角新增"
    >
      <el-table-column label="#" width="50" align="center">
        <template #default="{ $index }">{{ $index + 1 }}</template>
      </el-table-column>
      <el-table-column label="name" min-width="160">
        <template #default="{ row }">
          <el-input v-model="row.name" placeholder="列名" />
        </template>
      </el-table-column>
      <el-table-column label="type" width="160">
        <template #default="{ row }">
          <el-input v-model="row.type" placeholder="bigint / string / ..." />
        </template>
      </el-table-column>
      <el-table-column label="中文名" min-width="160">
        <template #default="{ row }">
          <el-input v-model="row.cn_name" placeholder="业务中文名" />
        </template>
      </el-table-column>
      <el-table-column label="口径" min-width="220">
        <template #default="{ row }">
          <el-input v-model="row.semantic" placeholder="字段口径/说明" />
        </template>
      </el-table-column>
      <el-table-column label="敏感度" width="140">
        <template #default="{ row }">
          <el-select v-model="row.sensitivity" clearable placeholder="—">
            <el-option label="public" value="public" />
            <el-option label="internal" value="internal" />
            <el-option label="sensitive" value="sensitive" />
          </el-select>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="160" fixed="right">
        <template #default="{ $index }">
          <el-button
            link
            size="small"
            :icon="Top"
            :disabled="$index === 0"
            @click="move($index, -1)"
          />
          <el-button
            link
            size="small"
            :icon="Bottom"
            :disabled="$index === rows.length - 1"
            @click="move($index, 1)"
          />
          <el-button link size="small" type="danger" :icon="Delete" @click="remove($index)" />
        </template>
      </el-table-column>
    </el-table>

    <CodeEditor
      v-if="mode === 'json'"
      v-model="jsonText"
      language="json"
      height="420px"
      word-wrap="off"
    />
    <el-alert
      v-if="mode === 'json' && jsonError"
      :title="jsonError"
      type="error"
      :closable="false"
      style="margin-top: var(--ht-space-2)"
    />
  </div>
</template>

<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import { Bottom, Delete, Plus, Top } from '@element-plus/icons-vue'
import CodeEditor from './CodeEditor.vue'
import type { ColumnMeta } from '../api/tables'

const props = defineProps<{ modelValue: ColumnMeta[] }>()
const emit = defineEmits<{ (e: 'update:modelValue', v: ColumnMeta[]): void }>()

const rows = ref<ColumnMeta[]>(clone(props.modelValue ?? []))
const mode = ref<'table' | 'json'>('table')
const modeOptions = [
  { label: '表格', value: 'table' },
  { label: 'JSON', value: 'json' },
]

const jsonText = ref(JSON.stringify(rows.value, null, 2))
const jsonError = ref<string | null>(null)
let syncingFromProp = false

function clone(arr: ColumnMeta[]): ColumnMeta[] {
  return arr.map((c) => ({ ...c }))
}

function sameStripped(a: ColumnMeta[], b: ColumnMeta[]): boolean {
  if (a.length !== b.length) return false
  for (let i = 0; i < a.length; i++) {
    if (JSON.stringify(a[i]) !== JSON.stringify(b[i])) return false
  }
  return true
}

watch(
  () => props.modelValue,
  (v) => {
    const next = v ?? []
    if (sameStripped(next.map(stripEmpty), rows.value.map(stripEmpty))) return
    syncingFromProp = true
    rows.value = clone(next)
    jsonText.value = JSON.stringify(rows.value, null, 2)
    nextTick(() => {
      syncingFromProp = false
    })
  },
)

watch(
  rows,
  (v) => {
    if (mode.value === 'table') jsonText.value = JSON.stringify(v, null, 2)
    if (syncingFromProp) return
    emit('update:modelValue', v.map(stripEmpty))
  },
  { deep: true },
)

watch(jsonText, (text) => {
  if (mode.value !== 'json') return
  try {
    const parsed = JSON.parse(text || '[]') as unknown
    if (!Array.isArray(parsed)) throw new Error('columns_json 必须是数组')
    rows.value = parsed as ColumnMeta[]
    jsonError.value = null
    if (!syncingFromProp) emit('update:modelValue', rows.value.map(stripEmpty))
  } catch (e) {
    jsonError.value = (e as Error).message
  }
})

function stripEmpty(c: ColumnMeta): ColumnMeta {
  const out: ColumnMeta = { name: c.name }
  if (c.type) out.type = c.type
  if (c.cn_name) out.cn_name = c.cn_name
  if (c.semantic) out.semantic = c.semantic
  for (const [k, v] of Object.entries(c)) {
    if (k === 'name' || k === 'type' || k === 'cn_name' || k === 'semantic') continue
    if (k === 'comment') continue
    if (v == null || v === '') continue
    out[k] = v
  }
  return out
}

function addRow() {
  rows.value = [...rows.value, { name: '', type: '', cn_name: '', semantic: '' }]
}
function remove(i: number) {
  rows.value = rows.value.filter((_, idx) => idx !== i)
}
function move(i: number, dir: -1 | 1) {
  const j = i + dir
  if (j < 0 || j >= rows.value.length) return
  const next = [...rows.value]
  ;[next[i], next[j]] = [next[j], next[i]]
  rows.value = next
}
</script>

<style scoped>
.columns-editor {
  display: flex;
  flex-direction: column;
  gap: var(--ht-space-2);
}
.columns-editor__toolbar {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
}
.columns-editor__spacer {
  flex: 1;
}
.columns-editor__counter {
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-xs);
}
.columns-editor__table {
  width: 100%;
}
</style>
