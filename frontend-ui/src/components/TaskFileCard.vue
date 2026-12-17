<template>
  <v-card elevation="2" class="h-100 d-flex flex-column border">
    <v-card-title class="d-flex flex-column align-start pa-4">
      <div class="d-flex align-center flex-wrap w-100">
        <div class="text-body-large text-truncate flex-grow-1">
          {{ displayName }}
        </div>

        <div v-if="file.info === undefined" class="text-body-small text-grey ml-2">
          Loading metadata...
        </div>
      </div>

      <div v-if="file.info?.metadata" class="d-flex align-center flex-wrap mt-2 ga-2">
        <v-chip v-if="file.info.metadata.Flavour" size="small" variant="tonal" color="primary">
          {{ file.info.metadata.Flavour }}
        </v-chip>

        <v-chip v-if="file.info.metadata.Date" size="small" variant="outlined">
          <v-icon start size="small">mdi-calendar</v-icon>
          {{ file.info.metadata.Date }}
        </v-chip>
      </div>
    </v-card-title>

    <v-divider />

    <v-card-text class="pa-4">
      <div class="d-flex flex-column ga-2">
        <div class="d-flex justify-space-between align-center">
          <div class="text-body-medium font-weight-medium">Size</div>
          <div class="text-body-medium font-weight-medium">
            {{ file.size != null ? formattedBytesSize(file.size) : '-' }}
          </div>
        </div>

        <div class="d-flex justify-space-between align-center">
          <div class="text-body-medium font-weight-medium">Created After</div>
          <v-tooltip
            :text="file.created_timestamp ? formatDt(file.created_timestamp) : ''"
            :disabled="!file.created_timestamp"
          >
            <template #activator="{ props: tooltipProps }">
              <div v-bind="tooltipProps" class="text-body-medium font-weight-medium">
                {{ createdAfterTime }}
              </div>
            </template>
          </v-tooltip>
        </div>

        <div v-if="file.uploaded_timestamp" class="d-flex justify-space-between align-center">
          <div class="text-body-medium font-weight-medium">Upload Duration</div>
          <v-tooltip :text="formatDt(file.uploaded_timestamp)">
            <template #activator="{ props: tooltipProps }">
              <div v-bind="tooltipProps" class="text-body-medium font-weight-medium">
                {{ uploadDurationTime }}
              </div>
            </template>
          </v-tooltip>
        </div>

        <div
          v-else-if="file.failed_timestamp || (!file.uploaded_timestamp && isTaskFailed)"
          class="d-flex justify-space-between align-center"
        >
          <div class="text-body-medium font-weight-medium">Upload Status</div>
          <div class="text-body-medium text-error d-flex align-center ga-1">
            <span>Failed</span>
          </div>
        </div>

        <div v-else class="d-flex justify-space-between align-center">
          <div class="text-body-medium font-weight-medium">Upload Status</div>
          <div class="text-body-medium text-grey d-flex align-center ga-1">
            <v-progress-circular indeterminate size="16" width="2" color="primary" />
            <span>Uploading...</span>
          </div>
        </div>

        <div class="d-flex justify-space-between align-center">
          <div class="text-body-medium font-weight-medium">Quality Check</div>
          <div v-if="file.check_result != null" class="d-flex align-center">
            <v-tooltip :text="`Return code: ${file.check_result}`">
              <template #activator="{ props: tooltipProps }">
                <v-icon
                  v-bind="tooltipProps"
                  :color="file.check_result === 0 ? 'success' : 'error'"
                  size="small"
                >
                  {{ file.check_result === 0 ? 'mdi-check-circle' : 'mdi-close-circle' }}
                </v-icon>
              </template>
            </v-tooltip>
            <v-btn
              v-if="checksUrl"
              variant="text"
              size="x-small"
              class="ml-1 pa-0"
              :href="checksUrl"
              target="_blank"
              rel="noopener noreferrer"
              icon
              density="compact"
            >
              <v-icon size="small">mdi-download</v-icon>
            </v-btn>
          </div>
          <div v-else class="text-body-medium text-grey">-</div>
        </div>

        <div
          v-if="file.cms_notified || file.cms_notification_failed_permanently"
          class="d-flex justify-space-between align-center"
        >
          <div class="text-body-medium font-weight-medium">CMS Status</div>
          <div v-if="file.cms_notification_failed_permanently" class="d-flex align-center ga-1">
            <v-tooltip :text="cmsPermanentFailureTooltip" location="top">
              <template #activator="{ props: tooltipProps }">
                <div
                  v-bind="tooltipProps"
                  class="text-body-medium text-error d-flex align-center ga-1"
                >
                  <v-icon color="error" size="small">mdi-alert-circle</v-icon>
                  <span>Failed permanently</span>
                </div>
              </template>
            </v-tooltip>
          </div>
          <div v-else-if="!cmsBookId" class="text-body-medium text-grey">-</div>
          <div v-else-if="cmsChecking" class="text-body-medium text-grey d-flex align-center ga-1">
            <v-progress-circular indeterminate size="16" width="2" color="primary" />
            <span>Checking...</span>
          </div>
          <div v-else-if="cmsTarget" class="d-flex align-center ga-1">
            <v-tooltip
              :text="
                cmsTarget.kind === 'book' ? 'Book available in CMS' : 'Notification sent to CMS'
              "
              location="top"
            >
              <template #activator="{ props: tooltipProps }">
                <v-icon
                  v-bind="tooltipProps"
                  :color="cmsTarget.kind === 'book' ? 'success' : 'info'"
                  size="small"
                >
                  {{ cmsTarget.kind === 'book' ? 'mdi-book-check' : 'mdi-bell-check' }}
                </v-icon>
              </template>
            </v-tooltip>
            <span class="text-body-medium">
              {{ cmsTarget.kind === 'book' ? 'Published' : 'Notified' }}
            </span>
            <v-tooltip
              :text="cmsTarget.kind === 'book' ? 'View book in CMS' : 'View notification in CMS'"
              location="top"
            >
              <template #activator="{ props: tooltipProps }">
                <v-btn
                  v-bind="tooltipProps"
                  :href="cmsTarget.url"
                  target="_blank"
                  rel="noopener noreferrer"
                  variant="text"
                  size="x-small"
                  class="pa-0"
                  icon
                  density="compact"
                >
                  <v-icon size="small">mdi-open-in-new</v-icon>
                </v-btn>
              </template>
            </v-tooltip>
          </div>
          <div v-else class="text-body-medium text-grey">Not found</div>
        </div>
      </div>
    </v-card-text>

    <v-divider />

    <v-card-actions class="pa-3 justify-end">
      <v-menu
        v-if="file.info && Object.keys(file.info).length > 0"
        location="bottom"
        :close-on-content-click="false"
      >
        <template #activator="{ props: menuProps }">
          <v-tooltip location="top">
            <template #activator="{ props: tooltipProps }">
              <v-btn v-bind="{ ...menuProps, ...tooltipProps }" variant="text" size="small" icon>
                <v-icon>mdi-information</v-icon>
              </v-btn>
            </template>
            <span>File Info</span>
          </v-tooltip>
        </template>
        <FileInfoTable :file-info="file.info" />
      </v-menu>

      <template v-if="file.uploaded_timestamp">
        <ZimUrlButtons v-if="file.zim_urls && file.zim_urls.length > 0" :urls="file.zim_urls" />
        <v-tooltip v-else-if="file.zim_urls == null" location="top">
          <template #activator="{ props: tooltipProps }">
            <v-btn
              v-bind="tooltipProps"
              :href="fallbackDownloadUrl"
              target="_blank"
              variant="text"
              icon
              size="small"
            >
              <v-icon>mdi-download</v-icon>
            </v-btn>
          </template>
          <span>Download</span>
        </v-tooltip>
      </template>
    </v-card-actions>
  </v-card>
</template>

<script setup lang="ts">
import FileInfoTable from '@/components/FileInfoTable.vue'
import ZimUrlButtons from '@/components/ZimUrlButtons.vue'
import { useCmsStore } from '@/stores/cms'
import { TaskStatus } from '@/types/base'
import type { CmsTarget } from '@/types/cms'
import type { Task, TaskFile, ZimUrl } from '@/types/tasks'
import { formatDt, formatDurationBetween, formattedBytesSize } from '@/utils/format'
import { checkUrl } from '@/utils/offliner'
import { getTimestampStringForStatus } from '@/utils/timestamp'
import { computed, ref, watch } from 'vue'

// Props
interface Props {
  file: TaskFile
  task: Task
  kiwixDownloadUrl: string
  smAndDown: boolean
}

const props = defineProps<Props>()

const isTaskFailed = computed(() => {
  return (
    props.task.status === TaskStatus.failed ||
    props.task.status === TaskStatus.canceled ||
    props.task.status === TaskStatus.scraper_killed
  )
})

const displayName = computed(() => {
  return props.file.info?.metadata?.Name || props.file.name
})

const createdAfterTime = computed(() => {
  if (!props.file.created_timestamp) return '-'
  return formatDurationBetween(
    getTimestampStringForStatus(props.task.timestamp, 'scraper_started'),
    props.file.created_timestamp,
  )
})

const uploadDurationTime = computed(() => {
  if (!props.file.uploaded_timestamp || !props.file.created_timestamp) return '-'
  return formatDurationBetween(props.file.created_timestamp, props.file.uploaded_timestamp)
})

const checksUrl = computed(() => {
  if (props.file.zim_urls == null) {
    // Fall back to old behaviour when zim_urls is not available
    if (!props.file.check_filename) return ''
    return checkUrl(props.task, props.file.check_filename)
  }
  return props.file.zim_urls?.find((url: ZimUrl) => url.kind === 'zimcheck')?.url
})

const fallbackDownloadUrl = computed(() => {
  return `${props.kiwixDownloadUrl}${props.task.config.warehouse_path}/${props.file.name}`
})

const cmsStore = useCmsStore()
const cmsBookId = computed(() => props.file.info?.id || '')
const cmsTarget = ref<CmsTarget | null>(null)
const cmsChecking = ref(false)
const cmsPermanentFailureTooltip = computed(() => {
  if (props.file.cms_on) {
    return `CMS notification failed permanently on ${formatDt(props.file.cms_on)} and will not be retried`
  }
  return 'CMS notification failed permanently and will not be retried'
})

const resolveCms = async () => {
  if (!props.file.cms_notified || !cmsBookId.value) {
    cmsTarget.value = null
    cmsChecking.value = false
    return
  }
  cmsChecking.value = true
  cmsTarget.value = await cmsStore.resolveCmsTarget(cmsBookId.value)
  cmsChecking.value = false
}

watch(() => [props.file.cms_notified, cmsBookId.value] as const, resolveCms, { immediate: true })
</script>
