<template>
  <div class="contract-ref-picker">
    <template v-if="readonly">
      <div v-for="g in groups" :key="g.key" class="ref-row">
        <span class="ref-label">{{ g.label }}</span>
        <span v-if="!selected[g.key].length" class="ref-empty">未声明</span>
        <el-tag
          v-for="code in selected[g.key]"
          :key="code"
          :type="tagType(g.kind, code)"
          size="small"
          class="ref-tag"
        >
          {{ display(g.kind, code) }}
        </el-tag>
      </div>
    </template>
    <template v-else>
      <div v-for="g in groups" :key="g.key" class="ref-row">
        <span class="ref-label">{{ g.label }}</span>
        <el-select
          :model-value="selected[g.key]"
          multiple
          filterable
          clearable
          :placeholder="`按名称或 code 搜索${g.short}`"
          style="flex: 1"
          @update:model-value="(v: string[]) => onPick(g.key, v)"
        >
          <el-option
            v-for="o in pickable(g.kind, g.key)"
            :key="o.code"
            :label="`${o.name}（${o.code}）${o.enabled ? '' : '［已停用］'}`"
            :value="o.code"
          >
            <span :class="{ 'opt-off': !o.enabled }">{{ o.name }}</span>
            <span class="opt-code">{{ o.code }}{{ o.enabled ? '' : ' · 已停用' }}</span>
          </el-option>
        </el-select>
      </div>
      <p class="ref-hint">与上方 contract 中的 {{ keyNames }} 双向同步；所选方法 / 指标需一起编入角色包。</p>
    </template>
  </div>
</template>

<script lang="ts">
import { contentWriteSeqNow, methodsApi, metricsApi, type ContentListItem } from '../api/content'

type RefKind = 'method' | 'metric'

// 同一页面里新建表单 / 详情 / 编辑各挂一个实例，打开详情再点编辑会反复挂载：
// 选项（在用 + 归档）共用一次请求，短时缓存。本页有新建 / 编辑 / 启停内容资产（写序号变了）
// 或超过 TTL 就重拉，免得刚建的方法显示成「不存在」、刚停用的还能选。
const OPTIONS_TTL_MS = 30_000
let optionsCache: { at: number; seq: number; data: Promise<Record<RefKind, ContentListItem[]>> } | null = null

function loadOptions(): Promise<Record<RefKind, ContentListItem[]>> {
  if (
    optionsCache &&
    optionsCache.seq === contentWriteSeqNow() &&
    Date.now() - optionsCache.at < OPTIONS_TTL_MS
  )
    return optionsCache.data
  // 在用 + 归档都拉：已停用资产不进下拉，但已选中的要能显示名称并标出来，好让人删掉
  const data = Promise.all([
    methodsApi.list(),
    methodsApi.list({ archived: true }),
    metricsApi.list(),
    metricsApi.list({ archived: true }),
  ]).then(([mth, mthOff, mq, mqOff]) => ({ method: [...mth, ...mthOff], metric: [...mq, ...mqOff] }))
  data.catch(() => {
    if (optionsCache?.data === data) optionsCache = null
  })
  optionsCache = { at: Date.now(), seq: contentWriteSeqNow(), data }
  return data
}
</script>

<script setup lang="ts">
/**
 * 工作流 contract 标准引用键（depends_on_methods / depends_on_metrics）的 code 选择器。
 * 编辑态以 contract JSON 文本为唯一真源：选中项从文本解析，改选项时改写文本里这两个键、保留其余键；
 * 文本暂时不是合法 JSON 时沿用上次解析结果，且不允许经选择器改写（免得冲掉手写内容）。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { enabledOrSelected } from '../utils/enabledOrSelected'
import { parseJsonObject } from '../utils/jsonObject'

type RefKey = 'depends_on_methods' | 'depends_on_metrics'

const props = defineProps<{
  /** 编辑态：contract JSON 文本（v-model） */
  modelValue?: string
  /** 只读态：contract 对象 */
  contract?: Record<string, unknown> | null
  readonly?: boolean
}>()
const emit = defineEmits<{ (e: 'update:modelValue', v: string): void }>()

const groups: { key: RefKey; kind: RefKind; label: string; short: string }[] = [
  { key: 'depends_on_methods', kind: 'method', label: '依赖方法', short: '方法' },
  { key: 'depends_on_metrics', kind: 'metric', label: '依赖指标', short: '指标' },
]
const keyNames = groups.map((g) => g.key).join(' / ')

/** null = 尚未加载（只读标签先不判红 / 橙） */
const options = ref<Record<RefKind, ContentListItem[]> | null>(null)
const byCode = computed(
  () =>
    Object.fromEntries(
      groups.map((g) => [g.kind, new Map((options.value?.[g.kind] ?? []).map((o) => [o.code, o]))]),
    ) as Record<RefKind, Map<string, ContentListItem>>,
)

onMounted(async () => {
  options.value = await loadOptions()
})

function tryParse(text: string | undefined): Record<string, unknown> | null {
  try {
    return parseJsonObject(text)
  } catch {
    return null
  }
}

function codesOf(contract: Record<string, unknown>, key: RefKey): string[] {
  const v = contract[key]
  return Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string' && !!x) : []
}

const lastValid = ref<Record<string, unknown>>({})
watch(
  () => props.modelValue,
  (text) => {
    const parsed = tryParse(text)
    if (parsed) lastValid.value = parsed
  },
  { immediate: true },
)
const current = computed(() => (props.readonly ? props.contract ?? {} : lastValid.value))
const selected = computed(
  () => Object.fromEntries(groups.map((g) => [g.key, codesOf(current.value, g.key)])) as Record<RefKey, string[]>,
)

function onPick(key: RefKey, codes: string[]) {
  const parsed = tryParse(props.modelValue)
  if (!parsed) {
    ElMessage.warning('contract 当前不是合法 JSON 对象，先修正文本再用选择器')
    return
  }
  if (codes.length) parsed[key] = codes
  else delete parsed[key]
  emit('update:modelValue', JSON.stringify(parsed, null, 2))
}

function pickable(kind: RefKind, key: RefKey): ContentListItem[] {
  return enabledOrSelected(options.value?.[kind] ?? [], selected.value[key])
}

function display(kind: RefKind, code: string): string {
  const o = byCode.value[kind].get(code)
  return o ? `${o.name}（${code}）` : code
}

function tagType(kind: RefKind, code: string): 'info' | 'danger' | 'warning' {
  if (!options.value) return 'info'
  const o = byCode.value[kind].get(code)
  if (!o) return 'danger'
  return o.enabled ? 'info' : 'warning'
}
</script>

<style scoped>
.contract-ref-picker {
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: 100%;
}
.ref-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.ref-label {
  flex: 0 0 64px;
  color: var(--el-text-color-secondary);
  font-size: 13px;
}
.ref-empty {
  color: var(--el-text-color-placeholder);
  font-size: 13px;
}
.ref-hint {
  margin: 0;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}
.opt-off {
  color: var(--el-text-color-placeholder);
}
.opt-code {
  float: right;
  margin-left: 12px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}
</style>
