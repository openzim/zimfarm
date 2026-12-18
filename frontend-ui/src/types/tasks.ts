import type { BaseTask, ConfigWithOnlyResources, TaskStatus, MostRecentTask } from '@/types/base'
import type { ExpandedRecipeConfig, RecipeNotification } from '@/types/recipe'

export interface TaskLight extends BaseTask {
  config: ConfigWithOnlyResources
  recipe_enabled?: boolean | null
  recipe_most_recent_task?: MostRecentTask | null
}

export interface TaskEvent {
  code: TaskStatus
  timestamp: string
}

export interface ZimUrl {
  kind: 'view' | 'download' | 'zimcheck'
  url: string
  collection: string
}

export interface TaskFileInfo {
  id: string
  counter: Record<string, number>
  article_count: number
  media_count: number
  size: number
  metadata: Record<string, string>
}

export interface TaskFile {
  name: string
  size?: number | null
  created_timestamp?: string | null
  uploaded_timestamp?: string | null
  failed_timestamp?: string | null
  check_timestamp?: string | null
  cms_on?: string | null
  cms_notified?: boolean | null
  cms_notification_failed_permanently?: boolean
  status: string
  check_result?: number | null
  check_filename?: string | null
  check_upload_timestamp?: string | null
  info?: TaskFileInfo
  zim_urls: ZimUrl[] | null
}

export interface TaskResourceUsage {
  max?: number | null
}

export interface TaskCPUUsage {
  max?: number
  avg?: number
}

export interface TaskContainer {
  command: string[]
  exit_code?: number
  stdout?: string
  stderr?: string
  log: string
  image: string
  artifacts?: string
  progress?: {
    overall: number
    done: number
    total: number
  } | null
  stats?: {
    memory?: TaskResourceUsage
    disk?: TaskResourceUsage
    cpu?: TaskCPUUsage
  }
}

export interface TaskDebug {
  exception?: string
  traceback?: string
  log?: string
}

export interface UploadConfig {
  expiration: number
  upload_uri: string
}

export interface ZimUploadConfig extends UploadConfig {
  zimcheck: string
}

export interface TaskUpload {
  zim: ZimUploadConfig
  logs: UploadConfig
  artifacts?: UploadConfig
  check?: UploadConfig
}

export interface Task extends BaseTask {
  config: ExpandedRecipeConfig
  events: TaskEvent[]
  debug: TaskDebug
  canceled_by: string | null
  container: TaskContainer
  notification: RecipeNotification | null
  files: Record<string, TaskFile>
  upload: TaskUpload
  version: string
  offliner: string
}
