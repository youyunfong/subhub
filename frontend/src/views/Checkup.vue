<script setup>
// 体检页：显示上次体检时间，立即体检 → 轮询进度 → CheckupReport 摘要。
import { computed, onMounted, ref } from "vue";
import {
  NAlert,
  NButton,
  NCard,
  NProgress,
  NSpace,
  NStatistic,
  NTag,
  useMessage,
} from "naive-ui";
import { api, pollTask } from "../api.js";
import { t } from "../i18n.js";

const emit = defineEmits(["library-changed"]);
const message = useMessage();

const health = ref(null);
const running = ref(false);
const progress = ref({ done: 0, total: 0, last_name: null });
const report = ref(null); // done 后的 CheckupReport
const errorMsg = ref("");

const progressPercent = computed(() => {
  const { done, total } = progress.value;
  return total > 0 ? Math.round((done / total) * 100) : 0;
});

const lastCheckupText = computed(() => {
  const ts = health.value?.last_checkup;
  return ts ? new Date(ts * 1000).toLocaleString() : t("checkup.never");
});

async function loadHealth() {
  try {
    health.value = await api.getHealth();
  } catch (e) {
    errorMsg.value = e.message;
  }
}

async function startCheckup() {
  running.value = true;
  report.value = null;
  errorMsg.value = "";
  try {
    const { task_id } = await api.startCheckup();
    const final = await pollTask(task_id, {
      onTick(snap) {
        progress.value = snap.progress || progress.value;
      },
    });
    if (final.status === "failed") {
      errorMsg.value = final.error || t("checkup.failed");
      message.error(errorMsg.value);
    } else {
      report.value = final.report;
      message.success(t("checkup.done"));
      emit("library-changed");
    }
  } catch (e) {
    errorMsg.value = e.message;
    message.error(`${t("common.error")}: ${e.message}`);
  } finally {
    running.value = false;
    loadHealth();
  }
}

onMounted(loadHealth);
</script>

<template>
  <div class="page">
    <h2 class="page-title">{{ t('checkup.title') }}</h2>
    <p class="page-subtitle">{{ t('checkup.subtitle') }}</p>

    <n-card size="small">
      <n-space align="center" size="medium">
        <n-tag>{{ t('checkup.lastCheckup') }}: {{ lastCheckupText }}</n-tag>
        <n-tag :type="health?.overdue ? 'warning' : 'success'">
          {{ health?.overdue ? t('checkup.overdue') : t('checkup.fresh') }}
        </n-tag>
        <n-button type="primary" :loading="running" @click="startCheckup">
          {{ running ? t('checkup.running') : t('checkup.start') }}
        </n-button>
      </n-space>
    </n-card>

    <!-- 进度 -->
    <n-card
      v-if="running"
      :title="t('checkup.progress')"
      size="small"
      style="margin-top: 16px"
    >
      <n-progress type="line" :percentage="progressPercent" processing />
      <p style="margin: 8px 0 0">
        {{ t('checkup.progressOf', { done: progress.done, total: progress.total }) }}
        <span v-if="progress.last_name" class="mono" style="opacity: 0.75">
          · {{ t('checkup.current', { name: progress.last_name }) }}
        </span>
      </p>
    </n-card>

    <n-alert v-if="errorMsg" type="error" style="margin-top: 16px">
      {{ errorMsg }}
    </n-alert>

    <!-- 体检报告 -->
    <n-card
      v-if="report"
      :title="t('checkup.reportTitle')"
      size="small"
      style="margin-top: 16px"
    >
      <n-alert
        :type="report.self_check_passed ? 'success' : 'warning'"
        style="margin-bottom: 16px"
      >
        {{
          report.self_check_passed
            ? t('checkup.selfCheckPassed')
            : t('checkup.selfCheckFailed')
        }}
      </n-alert>
      <n-space size="large" item-style="min-width: 110px">
        <n-statistic :label="t('checkup.probed')" :value="report.probed" />
        <n-statistic :label="t('checkup.alive')" :value="report.alive" />
        <n-statistic :label="t('checkup.flaky')" :value="report.flaky" />
        <n-statistic :label="t('checkup.dead')" :value="report.dead" />
        <n-statistic :label="t('checkup.removed')" :value="report.removed.length" />
      </n-space>
      <p
        v-if="report.removed.length"
        class="mono"
        style="margin: 14px 0 0; opacity: 0.85"
      >
        {{ t('checkup.removedList', { names: report.removed.join(', ') }) }}
      </p>
    </n-card>
  </div>
</template>
