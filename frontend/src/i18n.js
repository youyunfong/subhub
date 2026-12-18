// 极简 i18n：reactive locale + t(key)；默认 zh，localStorage 记忆。
import { reactive } from "vue";
import zh from "./locales/zh.js";
import en from "./locales/en.js";

const DICTS = { zh, en };
const STORAGE_KEY = "nodesift.locale";

function initialLocale() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    if (saved === "zh" || saved === "en") return saved;
  } catch {
    /* localStorage 不可用时退回默认 */
  }
  return "zh";
}

export const i18n = reactive({
  locale: initialLocale(),
});

export function setLocale(locale) {
  if (locale !== "zh" && locale !== "en") return;
  i18n.locale = locale;
  try {
    localStorage.setItem(STORAGE_KEY, locale);
  } catch {
    /* 忽略持久化失败 */
  }
}

export function toggleLocale() {
  setLocale(i18n.locale === "zh" ? "en" : "zh");
}

// t('integrate.title') -> 字典值；支持 t('x.y', {n: 1}) 插值 {placeholder}。
export function t(key, params) {
  const dict = DICTS[i18n.locale] || zh;
  let value = dict;
  for (const part of key.split(".")) {
    value = value == null ? undefined : value[part];
  }
  if (typeof value !== "string") return key; // 缺文案兜底：回显 key
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      value = value.split(`{${k}}`).join(String(v));
    }
  }
  return value;
}
