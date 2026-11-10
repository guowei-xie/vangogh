<template>
  <div class="payload-diff">
    <div class="payload-diff__toolbar">
      <el-segmented
        v-model="layout"
        :options="layoutOptions"
        size="small"
      />
      <el-checkbox v-model="showUnchanged">显示未改动字段</el-checkbox>
      <div class="payload-diff__spacer" />
      <span class="payload-diff__counter">
        变更 {{ changedCount }} / 共 {{ allKeys.length }}
      </span>
    </div>

    <div v-if="visibleKeys.length === 0" class="payload-diff__empty">
      所有字段保持不变
    </div>

    <div v-for="key in visibleKeys" :key="key" class="field-row">
      <div class="field-head">
        <span class="field-name">{{ key }}</span>
        <el-tag
          v-if="changed(key)"
          size="small"
          type="warning"
          effect="plain"
          round
        >
          已变更
        </el-tag>
        <el-tag v-else size="small" type="info" effect="plain" round>未改动</el-tag>
        <span class="field-lang">{{ languageFor(key) }}</span>
      </div>
      <CodeDiffEditor
        v-if="changed(key) || showUnchanged"
        :base="renderRaw(base?.[key])"
        :current="renderRaw(current[key])"
        :language="languageFor(key)"
        :height="heightFor(key)"
        :inline="layout === 'inline'"
      />
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import CodeDiffEditor from './CodeDiffEditor.vue'

const props = defineProps<{
  base: Record<string, unknown> | null
  current: Record<string, unknown>
  targetKind: string
}>()

const layout = ref<'side' | 'inline'>('side')
const showUnchanged = ref(false)

const layoutOptions = [
  { label: '并排', value: 'side' },
  { label: '行内', value: 'inline' },
]

const fieldOrder: Record<string, string[]> = {
  metric: ['code', 'name', 'definition', 'unit', 'drilldown_dims'],
  method: ['code', 'name', 'description', 'script_example', 'script_recommended_deps', 'params_schema'],
  sql_template: ['code', 'name', 'sql', 'params_schema', 'owner'],
  table_doc: ['table_name', 'description', 'sensitivity', 'columns_json'],
  system_prompt: ['code', 'name', 'content'],
  workflow: ['code', 'name', 'workflow_md', 'contract'],
  role_pack_version: [
    'version',
    'system_prompt_code',
    'sql_template_codes',
    'metric_codes',
    'method_codes',
    'workflow_codes',
    'table_acl',
    'change_summary',
  ],
}

// 字段 → Monaco 语言映射；未列出的回退到 plaintext / json
const fieldLanguage: Record<string, string> = {
  // sql 类
  sql: 'sql',
  definition: 'sql',
  // markdown 类
  description: 'markdown',
  workflow_md: 'markdown',
  content: 'markdown',
  change_summary: 'markdown',
  // python 类
  script_example: 'python',
}

const allKeys = computed<string[]>(() => {
  const preferred = fieldOrder[props.targetKind] ?? []
  const seen = new Set<string>()
  const out: string[] = []
  for (const k of preferred) {
    if (k in props.current || (props.base && k in props.base)) {
      out.push(k)
      seen.add(k)
    }
  }
  for (const k of Object.keys(props.current)) {
    if (!seen.has(k)) {
      out.push(k)
      seen.add(k)
    }
  }
  if (props.base) {
    for (const k of Object.keys(props.base)) {
      if (!seen.has(k)) {
        out.push(k)
        seen.add(k)
      }
    }
  }
  return out
})

const visibleKeys = computed(() =>
  showUnchanged.value ? allKeys.value : allKeys.value.filter((k) => changed(k)),
)

const changedCount = computed(() => allKeys.value.filter((k) => changed(k)).length)

function renderRaw(v: unknown): string {
  if (v === null || v === undefined) return ''
  if (typeof v === 'string') return v
  return JSON.stringify(v, null, 2)
}

function changed(key: string): boolean {
  if (!props.base) return true
  return renderRaw(props.base[key]) !== renderRaw(props.current[key])
}

function languageFor(key: string): string {
  if (fieldLanguage[key]) return fieldLanguage[key]
  // 值是对象/数组 → JSON
  const v = props.current[key] ?? props.base?.[key]
  if (v !== null && typeof v === 'object') return 'json'
  return 'plaintext'
}

function heightFor(key: string): string {
  // 长字段（sql / markdown / 大对象）给更大的高度
  const lang = languageFor(key)
  if (lang === 'sql' || lang === 'markdown' || lang === 'python') return '320px'
  const raw = renderRaw(props.current[key] ?? props.base?.[key])
  const lines = raw.split('\n').length
  if (lines > 14) return '320px'
  if (lines > 6) return '220px'
  return '140px'
}
</script>

<style scoped>
.payload-diff {
  display: flex;
  flex-direction: column;
  gap: var(--ht-space-3);
}
.payload-diff__toolbar {
  display: flex;
  align-items: center;
  gap: var(--ht-space-3);
  padding-bottom: var(--ht-space-2);
  border-bottom: 1px dashed var(--ht-card-border);
}
.payload-diff__spacer {
  flex: 1;
}
.payload-diff__counter {
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-sm);
}
.payload-diff__empty {
  padding: var(--ht-space-6);
  text-align: center;
  color: var(--ht-text-muted);
  background: var(--el-fill-color-light);
  border-radius: var(--ht-radius-md);
}
.field-row {
  display: flex;
  flex-direction: column;
  gap: var(--ht-space-1);
}
.field-head {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
}
.field-name {
  font-family: var(--ht-font-mono);
  font-size: var(--ht-font-size-sm);
  font-weight: 600;
  color: var(--ht-text-strong);
}
.field-lang {
  margin-left: auto;
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-xs);
}
</style>
