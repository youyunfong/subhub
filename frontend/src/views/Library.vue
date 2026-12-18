<script setup>
// 节点库页：节点表格 + 行删除 + 全库体检（原独立“体检”页合并到这里）。
import { computed, h, onMounted, ref } from "vue";
import {
  NAlert,
  NButton,
  NCard,
  NDataTable,
  NEmpty,
  NProgress,
  NSpace,
  NTag,
  useDialog,
  useMessage,
} from "naive-ui";
import { api, pollTask } from "../api.js";
import { t } from "../i18n.js";

const emit = defineEmits(["library-changed"]);
const message = useMessage();
const dialog = useDialog();

const nodes = ref([]);
const loading = ref(false);
const loaded = ref(false);

// 体检状态
const health = ref(null);
const running = ref(false);
const progress = ref({ done: 0, total: 0, last_name: null });
const report = ref(null); // done 后的 CheckupReport
const checkupError = ref("");

const progressPercent = computed(() => {
  const { done, total } = progress.value;
  return total > 0 ? Math.round((done / total) * 100) : 0;
});

function fmtTime(ts) {
  return ts ? new Date(ts * 1000).toLocaleString() : t("library.never");
}

const lastCheckupText = computed(() => {
  const ts = health.value?.last_checkup;
  return ts ? new Date(ts * 1000).toLocaleString() : t("checkup.never");
});

const columns = computed(() => [
  { title: t("library.cols.name"), key: "name", ellipsis: { tooltip: true } },
  { title: t("library.cols.protocol"), key: "protocol", width: 90 },
  { title: t("library.cols.server"), key: "server", ellipsis: { tooltip: true } },
  { title: t("library.cols.port"), key: "port", width: 80 },
  {
    title: t("library.cols.latency"),
    key: "avg_latency_ms",
    width: 110,
    render: (row) =>
      row.avg_latency_ms == null
        ? "—"
        : t("integrate.latencyMs", { ms: row.avg_latency_ms }),
  },
  {
    title: t("library.cols.failStreak"),
    key: "fail_streak",
    width: 100,
    render: (row) =>
      h(
        NTag,
        { size: "small", type: row.fail_streak > 0 ? "warning" : "success" },
        { default: () => row.fail_streak }
      ),
  },
  {
    title: t("library.cols.sources"),
    key: "sources",
    width: 130,
    ellipsis: true,
    render: (row) => (row.sources || []).join(", "),
  },
  {
    title: t("library.cols.lastAlive"),
    key: "last_alive",
    width: 170,
    render: (row) => fmtTime(row.last_alive),
  },
  {
    title: "",
    key: "actions",
    width: 90,
    render(row) {
      return h(
        NButton,
        { size: "tiny", type: "error", quaternary: true, onClick: () => confirmDelete(row) },
        { default: () => t("library.delete") }
      );
    },
  },
]);

async function load() {
  loading.value = true;
  try {
    const data = await api.getNodes();
    nodes.value = data.nodes || [];
    loaded.value = true;
  } catch (e) {
    message.error(`${t("common.error")}: ${e.message}`);
  } finally {
    loading.value = false;
  }
}

async function loadHealth() {
  try {
    health.value = await api.getHealth();
  } catch (e) {
    checkupError.value = e.message;
  }
}

async function startCheckup() {
  running.value = true;
  report.value = null;
  checkupError.value = "";
  try {
    const { task_id } = await api.startCheckup();
    const final = await pollTask(task_id, {
      onTick(snap) {
        progress.value = snap.progress || progress.value;
      },
    });
    if (final.status === "failed") {
      checkupError.value = final.error || t("checkup.failed");
      message.error(checkupError.value);
    } else {
      report.value = final.report;
      message.success(t("checkup.done"));
      emit("library-changed");
      await load();
    }
  } catch (e) {
    checkupError.value = e.message;
    message.error(`${t("common.error")}: ${e.message}`);
  } finally {
    running.value = false;
    loadHealth();
  }
}

function confirmDelete(row) {
  dialog.warning({
    title: t("library.confirmDeleteTitle"),
    content: t("library.confirmDeleteBody", { name: row.name }),
    positiveText: t("integrate.confirm"),
    negativeText: t("integrate.cancel"),
    onPositiveClick: async () => {
      try {
        await api.deleteNode(row.fingerprint);
        message.success(t("library.deleteDone", { name: row.name }));
        emit("library-changed");
        await load();
      } catch (e) {
        message.error(`${t("common.error")}: ${e.message}`);
      }
    },
  });
}

onMounted(() => {
  load();
  loadHealth();
});
</script>

<template>
  <div class="page library-page">
    <p class="page-subtitle">{{ t('library.subtitle') }}</p>

    <n-card size="small">
      <template #header>
        <div class="card-head">
          <span class="card-title">{{ t('library.title') }} ({{ nodes.length }})</span>
          <div class="head-tags">
            <n-tag size="small" :bordered="false">
              {{ t('checkup.lastCheckup') }}: {{ lastCheckupText }}
            </n-tag>
            <n-tag
              v-if="health"
              size="small"
              :bordered="false"
              :type="health.overdue ? 'warning' : 'success'"
            >
              {{ health.overdue ? t('checkup.overdue') : t('checkup.fresh') }}
            </n-tag>
          </div>
        </div>
      </template>
      <template #header-extra>
        <n-space align="center" size="small" :wrap="false">
          <n-button
            size="small"
            type="primary"
            secondary
            :loading="running"
            @click="startCheckup"
          >
            {{ running ? t('checkup.running') : t('checkup.start') }}
          </n-button>
          <n-button size="small" :loading="loading" @click="load">
            {{ t('library.refresh') }}
          </n-button>
        </n-space>
      </template>

      <!-- 体检进度 -->
      <div v-if="running" class="checkup-panel">
        <div class="panel-title">{{ t('checkup.progress') }}</div>
        <n-progress type="line" :percentage="progressPercent" processing />
        <p class="progress-text">
          {{ t('checkup.progressOf', { done: progress.done, total: progress.total }) }}
          <span v-if="progress.last_name" class="mono current-name">
            · {{ t('checkup.current', { name: progress.last_name }) }}
          </span>
        </p>
      </div>

      <n-alert v-if="checkupError" type="error" class="checkup-error">
        {{ checkupError }}
      </n-alert>

      <!-- 体检报告 -->
      <div v-if="report" class="checkup-panel report-panel">
        <div class="report-head">
          <span class="panel-title">{{ t('checkup.reportTitle') }}</span>
          <n-tag
            size="small"
            :bordered="false"
            :type="report.self_check_passed ? 'success' : 'warning'"
          >
            {{
              report.self_check_passed
                ? t('checkup.selfCheckPassed')
                : t('checkup.selfCheckFailed')
            }}
          </n-tag>
        </div>
        <div class="report-stats">
          <div class="report-stat">
            <span class="stat-num">{{ report.probed }}</span>
            <span class="stat-label">{{ t('checkup.probed') }}</span>
          </div>
          <div class="report-stat">
            <span class="stat-num alive">{{ report.alive }}</span>
            <span class="stat-label">{{ t('checkup.alive') }}</span>
          </div>
          <div class="report-stat">
            <span class="stat-num flaky">{{ report.flaky }}</span>
            <span class="stat-label">{{ t('checkup.flaky') }}</span>
          </div>
          <div class="report-stat">
            <span class="stat-num dead">{{ report.dead }}</span>
            <span class="stat-label">{{ t('checkup.dead') }}</span>
          </div>
          <div class="report-stat">
            <span class="stat-num">{{ report.removed.length }}</span>
            <span class="stat-label">{{ t('checkup.removed') }}</span>
          </div>
        </div>
        <p v-if="report.removed.length" class="mono removed-list">
          {{ t('checkup.removedList', { names: report.removed.join(', ') }) }}
        </p>
      </div>

      <n-empty
        v-if="loaded && !nodes.length"
        :description="t('library.empty')"
        style="padding: 32px 0"
      />
      <n-data-table
        v-else
        :columns="columns"
        :data="nodes"
        :row-key="(row) => row.fingerprint"
        :loading="loading"
        size="small"
        :max-height="560"
      />
    </n-card>
  </div>
</template>

<style scoped>
.card-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.card-title {
  font-size: 15px;
  font-weight: 600;
  color: #1f2329;
}
.head-tags {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.checkup-panel {
  padding: 12px 14px;
  margin-bottom: 14px;
  border: 1px solid #eef0f3;
  border-radius: 10px;
  background: #fbfcfd;
}
.panel-title {
  font-size: 13px;
  font-weight: 600;
  color: #344054;
}
.progress-text {
  margin: 8px 0 0;
  font-size: 13px;
  color: #667085;
}
.current-name {
  margin-left: 4px;
  color: #98a2b3;
}
.checkup-error {
  margin-bottom: 14px;
}
.report-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 10px;
}
.report-stats {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
}
.report-stat {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.stat-num {
  font-size: 20px;
  font-weight: 600;
  color: #1f2329;
  line-height: 1.2;
}
.stat-num.alive {
  color: #18a058;
}
.stat-num.flaky {
  color: #d97706;
}
.stat-num.dead {
  color: #d03050;
}
.stat-label {
  font-size: 12px;
  color: #667085;
}
.removed-list {
  margin: 12px 0 0;
  color: #667085;
  font-size: 12px;
  word-break: break-all;
}
@media (max-width: 720px) {
  .report-stats {
    grid-template-columns: repeat(3, 1fr);
  }
}
</style>
