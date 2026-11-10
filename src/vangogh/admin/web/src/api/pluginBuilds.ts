import client from './client'

export interface PluginChannelInfo {
  channel: string
  channel_dir: string
  current_version: string | null
  built_at: string | null
  sha256: string | null
  latest_filename: string | null
  size_bytes: number | null
  download_url: string | null
  install_doc_filename: string | null
  install_doc_url: string | null
}

export const pluginBuildsApi = {
  listChannels: () =>
    client.get<PluginChannelInfo[]>('/plugin-builds/channels').then((r) => r.data),
}
