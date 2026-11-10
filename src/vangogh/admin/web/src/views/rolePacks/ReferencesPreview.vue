<template>
  <div>
    <el-alert
      type="info"
      :closable="false"
      title="三件套为只读派生物"
      description="tables.md / metrics.md / methods.md 由内容仓库（metric_defs / method_defs / tables_meta active 版本）与角色包 table_acl 自动生成，不在此处直接编辑。如需修改请到对应「内容仓库」资产页或调整 table_acl 后另存为新版本。"
      style="margin-bottom: 12px"
    />
    <el-tabs type="border-card">
      <el-tab-pane label="tables">
        <pre class="ref-pre">{{ references.tables_md || '（空）' }}</pre>
      </el-tab-pane>
      <el-tab-pane label="metrics">
        <pre class="ref-pre">{{ references.metrics_md || '（空）' }}</pre>
      </el-tab-pane>
      <el-tab-pane label="methods">
        <pre class="ref-pre">{{ references.methods_md || '（空）' }}</pre>
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup lang="ts">
interface References {
  tables_md?: string
  metrics_md?: string
  methods_md?: string
}

defineProps<{ references: References }>()
</script>

<style scoped>
.ref-pre {
  white-space: pre-wrap;
  word-break: break-all;
  font-size: 13px;
  line-height: 1.6;
  margin: 0;
  background: #f5f7fa;
  padding: 10px 12px;
  border-radius: 4px;
  max-height: 400px;
  overflow-y: auto;
}
</style>
