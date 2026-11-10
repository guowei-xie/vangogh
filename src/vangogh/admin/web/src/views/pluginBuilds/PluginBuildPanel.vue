<template>
  <div class="page-toolbar">
    <span style="color: var(--ht-text-muted)">
      本页只展示产物；包由 scripts/build_plugin_release.sh（或 server_bootstrap.sh --with-plugins）构建
    </span>
  </div>

  <el-row :gutter="16" v-loading="loading" class="cards">
    <el-col
      v-for="ch in channels"
      :key="ch.channel"
      :xs="24"
      :sm="12"
      :md="12"
      :lg="8"
      :xl="6"
    >
      <el-card shadow="hover">
        <template #header>
          <span class="channel-name">{{ ch.channel }}</span>
        </template>

        <el-descriptions :column="1" size="small" border>
          <el-descriptions-item label="当前版本">
            <el-tag v-if="ch.current_version" type="success">{{ ch.current_version }}</el-tag>
            <span v-else style="color: var(--ht-text-muted)">未构建</span>
          </el-descriptions-item>
          <el-descriptions-item label="构建时间">
            <span v-if="ch.built_at" :title="formatDateTime(ch.built_at)">
              {{ formatRelative(ch.built_at) }}
            </span>
            <span v-else>-</span>
          </el-descriptions-item>
          <el-descriptions-item label="sha256">
            <span v-if="ch.sha256" class="mono">
              {{ ch.sha256.slice(0, 12) }}…
              <el-button link type="primary" @click="copy(ch.sha256!)">复制</el-button>
            </span>
            <span v-else>-</span>
          </el-descriptions-item>
          <el-descriptions-item label="文件大小">
            {{ ch.size_bytes != null ? formatBytes(ch.size_bytes) : '-' }}
          </el-descriptions-item>
          <el-descriptions-item label="下载">
            <a v-if="ch.download_url" :href="ch.download_url" target="_blank" rel="noopener">
              {{ ch.latest_filename }}
            </a>
            <span v-else style="color: var(--ht-text-muted)">
              未配置 gateway_url，可手动从 static/download/{{ ch.channel_dir }}/{{ ch.latest_filename || '-' }} 取
            </span>
          </el-descriptions-item>
          <el-descriptions-item label="安装说明">
            <template v-if="ch.install_doc_url">
              <a :href="ch.install_doc_url" target="_blank" rel="noopener">
                {{ ch.install_doc_filename }}
              </a>
              <el-button
                link
                type="primary"
                style="margin-left: 8px"
                @click="copy(ch.install_doc_url!, '已复制安装说明链接')"
              >
                复制链接
              </el-button>
            </template>
            <span v-else style="color: var(--ht-text-muted)">
              {{ ch.install_doc_filename ? '未配置 gateway_url' : '未构建' }}
            </span>
          </el-descriptions-item>
        </el-descriptions>
      </el-card>
    </el-col>
  </el-row>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { pluginBuildsApi, type PluginChannelInfo } from '../../api/pluginBuilds'
import { formatDateTime, formatRelative } from '../../utils/format'
import { copyText } from '../../utils/clipboard'

const channels = ref<PluginChannelInfo[]>([])
const loading = ref(false)

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(2)} MB`
}

async function copy(text: string, successMsg = '已复制'): Promise<void> {
  try {
    await copyText(text)
    ElMessage.success(successMsg)
  } catch {
    ElMessage.warning('复制失败，请手动复制')
  }
}

async function reload(): Promise<void> {
  loading.value = true
  try {
    channels.value = await pluginBuildsApi.listChannels()
  } finally {
    loading.value = false
  }
}

onMounted(reload)
</script>

<style scoped>
.cards {
  margin-top: 8px;
}
.cards .el-col {
  margin-bottom: 16px;
}
.channel-name {
  font-weight: 600;
}
.mono {
  font-family: ui-monospace, Menlo, Consolas, monospace;
}
</style>
