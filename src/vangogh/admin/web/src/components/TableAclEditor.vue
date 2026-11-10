<template>
  <div style="width: 100%">
    <div v-for="(entry, idx) in modelValue" :key="idx" class="acl-card">
      <div class="acl-card__header">
        <b>表 ACL #{{ idx + 1 }}</b>
        <el-button link type="danger" @click="remove(idx)">删除</el-button>
      </div>
      <div v-if="archivedNames.has(entry.table_name)" class="acl-warn">
        表 {{ entry.table_name }} 已下线：模型查不了，组合新版本也会被拒。请删除此条。
      </div>
      <div v-if="usage.dup.has(entry.table_name)" class="acl-warn">
        该表已在其他条目中配置。一张表只能配一条 ACL，保存前请合并为一条。
      </div>
      <el-form label-width="120px" size="small" style="margin-top: 8px">
        <el-form-item label="table_name">
          <TableNameSelect
            :model-value="entry.table_name"
            :options="tableOptions"
            :taken-first="usage.first"
            :idx="idx"
            @update:model-value="(v: string) => onTableChange(idx, v)"
          />
        </el-form-item>
        <el-form-item label="禁查列（黑名单）">
          <div style="width: 100%">
            <el-select
              :model-value="deniedCols(entry)"
              multiple
              filterable
              allow-create
              default-first-option
              placeholder="留空 = 全部列可查；选中的列将被禁止查询"
              style="width: 100%"
              @update:model-value="(v: string[]) => updateDenied(idx, v)"
              @visible-change="(open: boolean) => open && ensureColumns(entry.table_name)"
            >
              <el-option
                v-for="c in columnsFor(entry.table_name)"
                :key="c.name"
                :label="`${c.name}${c.cn_name ? ' — ' + c.cn_name : ''}`"
                :value="c.name"
              />
            </el-select>
            <div class="acl-hint">
              授权该表即默认可查其全部列；此处选中的列写入
              <code>!列名</code> 表示禁查，其余列仍可查。
            </div>
            <div v-if="legacyAllow(entry).length" class="acl-warn">
              检测到 {{ legacyAllow(entry).length }} 个历史"白名单"列条目（{{
                legacyAllow(entry).slice(0, 5).join('、')
              }}{{ legacyAllow(entry).length > 5 ? '…' : '' }}）。新版黑名单语义下它们
              <b>不再生效</b>（不会限制查询范围）。建议清理以免误解。
              <el-button link type="primary" @click="clearLegacy(idx)">清理</el-button>
            </div>
          </div>
        </el-form-item>
        <el-form-item label="row_filter_sql">
          <el-input
            :model-value="entry.row_filter_sql ?? ''"
            type="textarea"
            :rows="2"
            placeholder="可选；如 is_target = 1"
            @update:model-value="(v: string) => updateRowFilter(idx, v)"
          />
        </el-form-item>
      </el-form>
    </div>
    <el-button @click="add">+ 新增表 ACL</el-button>
    <el-button @click="batchVisible = true">批量添加表</el-button>

    <TableBatchPicker
      v-model="batchVisible"
      :options="tableOptions"
      :taken-first="usage.first"
      @confirm="addTables"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { tablesApi, type TableDetail, type TableListItem } from '../api/tables'
import TableNameSelect from './TableNameSelect.vue'
import TableBatchPicker from './TableBatchPicker.vue'
import type { TableAclEntry } from '../api/rolePacks'

const props = defineProps<{ modelValue: TableAclEntry[] }>()
const emit = defineEmits<{ (e: 'update:modelValue', v: TableAclEntry[]): void }>()

const tableOptions = ref<TableListItem[]>([])
// 已下线的表不进下拉；已配置的条目若指向它们，单独提示让人删掉。
// 只有存在「不在在用列表里」的条目时才去拉归档列表（绝大多数编辑场景省掉这次请求）。
const archivedNames = ref<Set<string>>(new Set())
const columnCache = ref<Record<string, TableDetail['columns']>>({})

// 只由表名构成的指纹。在 row_filter_sql / 禁列里敲字不会让它变，下面的 usage 因此
// 不重算、identity 不变，表名下拉的 props 不变、整棵子树跳过重渲染。
const tableNameKey = computed(() => props.modelValue.map((e) => e.table_name).join('\u0000'))

// 一张表只能配一条 ACL：库里 (owner, table_name) 是主键，重复条目保存时会撞主键。
// 一次遍历同时喂两件事：下拉置灰（first）、重复条目自己出声（dup）。
const usage = computed(() => {
  const first: Record<string, number> = {}
  const dup = new Set<string>()
  tableNameKey.value.split('\u0000').forEach((name, i) => {
    if (!name) return
    if (first[name] === undefined) first[name] = i
    else dup.add(name)
  })
  return { first, dup }
})

let liveNames: Set<string> | null = null
let archivedFetched = false

async function loadTables() {
  const live = await tablesApi.list()
  tableOptions.value = live
  liveNames = new Set(live.map((t) => t.name))
  await checkArchived()
}

// 「已下线」提示：父组件的 v-model 多是异步填的（挂载时常为空），所以跟着表名变化查；
// 只在出现不在在用列表里的表名时才拉一次归档列表，平时不多发请求。
async function checkArchived() {
  if (!liveNames || archivedFetched) return
  const known = liveNames
  if (!props.modelValue.some((e) => e.table_name && !known.has(e.table_name))) return
  archivedFetched = true
  try {
    const archived = await tablesApi.list({ archived: true })
    archivedNames.value = new Set(archived.map((t) => t.name))
  } catch {
    archivedFetched = false // 只影响提示，不挡编辑；下次表名变化再试
  }
}
onMounted(loadTables)
watch(tableNameKey, checkArchived)

async function ensureColumns(name: string) {
  if (!name || columnCache.value[name] !== undefined) return
  try {
    const d = await tablesApi.get(name)
    columnCache.value[name] = d.columns ?? []
  } catch {
    // 失败不写缓存：下次展开禁查列下拉时（@visible-change）还能重试
  }
}

function columnsFor(name: string): Array<Record<string, string>> {
  return (columnCache.value[name] ?? []) as Array<Record<string, string>>
}

// 黑名单语义：allowed_columns 中以 "!" 开头的条目表示禁查列。
function deniedCols(entry: TableAclEntry): string[] {
  return (entry.allowed_columns ?? [])
    .filter((c) => typeof c === 'string' && c.startsWith('!'))
    .map((c) => c.slice(1))
}

// 历史遗留的正向条目（非 "!"、非 "*"）：新模型下已无效，仅用于提示清理。
function legacyAllow(entry: TableAclEntry): string[] {
  return (entry.allowed_columns ?? []).filter(
    (c) => typeof c === 'string' && c !== '*' && !c.startsWith('!'),
  )
}

function emitUpdate(next: TableAclEntry[]) {
  emit('update:modelValue', next)
}

function newEntry(table_name = ''): TableAclEntry {
  return { table_name, allowed_columns: [], row_filter_sql: null }
}

function add() {
  // 默认空数组 = 全部列可查（黑名单为空）
  emitUpdate([...props.modelValue, newEntry()])
}

const batchVisible = ref(false)

// 加表即预取列，不等下拉展开：禁查列允许手敲建条目，列没到就敲回车会存下对不上真实列的
// 禁列，黑名单静默失效
function addTables(names: string[]) {
  emitUpdate([...props.modelValue, ...names.map(newEntry)])
  for (const n of names) void ensureColumns(n)
}

function remove(idx: number) {
  const next = props.modelValue.slice()
  next.splice(idx, 1)
  emitUpdate(next)
}

function patch(idx: number, fields: Partial<TableAclEntry>) {
  const next = props.modelValue.slice()
  next[idx] = { ...next[idx], ...fields }
  emitUpdate(next)
}

function onTableChange(idx: number, name: string) {
  patch(idx, { table_name: name })
  void ensureColumns(name)
}

function updateDenied(idx: number, cols: string[]) {
  // 去重并规范化为 "!列名"；正向/通配条目一律丢弃（新模型下无意义）
  const denied = Array.from(new Set(cols.map((c) => c.trim()).filter(Boolean)))
  patch(idx, { allowed_columns: denied.map((c) => `!${c}`) })
}

function clearLegacy(idx: number) {
  // 仅保留 "!col" 禁列条目，删除历史正向/通配条目
  const kept = (props.modelValue[idx].allowed_columns ?? []).filter(
    (c) => typeof c === 'string' && c.startsWith('!'),
  )
  patch(idx, { allowed_columns: kept })
}

function updateRowFilter(idx: number, v: string) {
  patch(idx, { row_filter_sql: v.trim() ? v : null })
}

// preload columns for existing entries
onMounted(() => {
  for (const e of props.modelValue) {
    if (e.table_name) void ensureColumns(e.table_name)
  }
})
</script>

<style scoped>
.acl-card {
  border: 1px solid #e4e7ed;
  border-radius: 4px;
  padding: 12px 16px;
  margin-bottom: 12px;
  background: #fafbfc;
}
.acl-card__header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.acl-hint {
  color: #909399;
  font-size: 12px;
  margin-top: 4px;
}
.acl-warn {
  color: #e6a23c;
  font-size: 12px;
  margin-top: 6px;
  line-height: 1.5;
}
</style>
