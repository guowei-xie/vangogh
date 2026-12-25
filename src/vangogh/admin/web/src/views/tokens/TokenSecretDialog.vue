<template>
  <el-dialog
    :model-value="modelValue"
    :title="title"
    width="620"
    :close-on-click-modal="false"
    :close-on-press-escape="false"
    :show-close="false"
  >
    <el-alert
      title="此 token 只显示一次，关闭后无法找回。请先复制 token 或安装文案再关闭。"
      type="warning"
      :closable="false"
      style="margin-bottom: 12px"
    />
    <div class="json-block" style="word-break: break-all">{{ token }}</div>
    <div style="margin-top: 8px; color: #909399; font-size: 12px">
      {{ idLabel ?? 'token_id' }} = {{ tokenId }} ｜ {{ userLabelName ?? 'user_label' }} = {{ userLabel }}
    </div>

    <template v-if="hasAnyUrl">
      <el-divider content-position="left">安装文案（可直接转发给使用人）</el-divider>
      <el-radio-group
        v-if="installChannels.length > 1"
        v-model="channelKey"
        size="small"
        style="margin-bottom: 8px"
      >
        <el-radio-button
          v-for="c in installChannels"
          :key="c.channel"
          :value="c.channel"
          :disabled="!c.install_doc_url"
        >
          {{ c.install_doc_url ? c.label : `${c.label}（未构建）` }}
        </el-radio-button>
      </el-radio-group>
      <el-input :model-value="message" type="textarea" :rows="10" readonly />
    </template>
    <el-alert
      v-else
      title="未配置 gateway_url 或安装说明尚未构建，无法生成安装文案；请只复制 token 并另行发送安装说明。"
      type="info"
      :closable="false"
      style="margin-top: 12px"
    />

    <template #footer>
      <el-button @click="copy(token, '已复制 token')">复制 token</el-button>
      <el-button v-if="hasAnyUrl" @click="copy(message, '已复制安装文案')">
        复制安装文案
      </el-button>
      <el-button type="primary" @click="$emit('saved')">我已保存</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import type { TokenInstallChannel } from '../../api/tokens'
import { copyText } from '../../utils/clipboard'
import { buildInstallMessage, type InstallMessageBuilder } from './installMessage'

const props = defineProps<{
  modelValue: boolean
  title: string
  token: string
  tokenId: number | null | undefined
  userLabel: string
  installChannels: TokenInstallChannel[]
  /** 文案模板，缺省为客户端插件模板。 */
  buildMessage?: InstallMessageBuilder
  idLabel?: string
  userLabelName?: string
}>()

defineEmits<{ saved: [] }>()

const available = computed(() => props.installChannels.filter((c) => c.install_doc_url))
const hasAnyUrl = computed(() => available.value.length > 0)

// 默认选第一个可用渠道（顺序由后端 TOKEN_INSTALL_CHANNELS 决定）。
const channelKey = ref('')
watch(
  () => [props.modelValue, props.installChannels] as const,
  () => {
    if (props.modelValue) channelKey.value = available.value[0]?.channel ?? ''
  },
  { immediate: true },
)

const message = computed(() => {
  const ch = available.value.find((c) => c.channel === channelKey.value)
  return ch ? (props.buildMessage ?? buildInstallMessage)(ch, props.token, props.userLabel) : ''
})

async function copy(text: string, okMsg: string) {
  if (!text) return
  try {
    await copyText(text)
    ElMessage.success(okMsg)
  } catch {
    ElMessage.error('复制失败，请手动选中文本复制')
  }
}
</script>
