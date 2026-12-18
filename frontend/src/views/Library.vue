<script setup>
// 节点库页：表格 + 行删除（确认弹窗）。
import { computed, h, onMounted, ref } from "vue";
import {
  NButton,
  NCard,
  NDataTable,
  NEmpty,
  NSpace,
  NTag,
  useDialog,
  useMessage,
} from "naive-ui";
import { api } from "../api.js";
import { t } from "../i18n.js";

const emit = defineEmits(["library-changed"]);
const message = useMessage();
const dialog = useDialog();

const nodes = ref([]);
const loading = ref(false);
const loaded = ref(false);

function fmtTime(ts) {
  return ts ? new Date(ts * 1000).toLocaleString() : t("library.never");
}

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

onMounted(load);
</script>

<template>
  <div class="page">
    <h2 class="page-title">{{ t('library.title') }}</h2>
    <p class="page-subtitle">{{ t('library.subtitle') }}</p>

    <n-card size="small">
      <template #header>
        <n-space align="center">
          <span>{{ t('library.title') }} ({{ nodes.length }})</span>
        </n-space>
      </template>
      <template #header-extra>
        <n-button size="small" :loading="loading" @click="load">
          {{ t('library.refresh') }}
        </n-button>
      </template>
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
