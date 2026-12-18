// 侧边栏图标：内联 SVG，避免引入额外图标依赖。
import { h } from "vue";

function svgIcon(ds) {
  return {
    name: "NodeSiftIcon",
    render() {
      return h(
        "svg",
        {
          viewBox: "0 0 24 24",
          width: "18",
          height: "18",
          fill: "none",
          stroke: "currentColor",
          "stroke-width": "1.8",
          "stroke-linecap": "round",
          "stroke-linejoin": "round",
          "aria-hidden": "true",
        },
        ds.map((d) => h("path", { d }))
      );
    },
  };
}

export const HomeIcon = svgIcon([
  "M3 10.5 12 3l9 7.5",
  "M5 9.5V21h14V9.5",
  "M9.5 21v-6h5v6",
]);

export const IntegrateIcon = svgIcon([
  "m12 3-9 4.5 9 4.5 9-4.5L12 3Z",
  "m3 12 9 4.5 9-4.5",
  "m3 16.5 9 4.5 9-4.5",
]);

export const LibraryIcon = svgIcon([
  "M12 2C7.6 2 4 3.3 4 5s3.6 3 8 3 8-1.3 8-3-3.6-3-8-3Z",
  "M4 5v6c0 1.7 3.6 3 8 3s8-1.3 8-3V5",
  "M4 11v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6",
]);

export const OutputIcon = svgIcon([
  "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4",
  "m7 10 5 5 5-5",
  "M12 15V3",
]);

export const HistoryIcon = svgIcon([
  "M3 12a9 9 0 1 0 3-6.7L3 8",
  "M3 3v5h5",
  "M12 7v5l3 2",
]);
