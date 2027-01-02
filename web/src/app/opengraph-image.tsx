import { ImageResponse } from "next/og";

import { SITE_NAME } from "@/lib/site";

// The card LinkedIn, Slack and X show for a link to the site, made at build time.
// Image rendering can't read CSS variables, so the colours are globals.css's, spelled out.
const INK = "#2a2237";
const CANVAS = "#fbf6ef";
const SURFACE = "#fffdf9";
const DOTS = ["#f7e7a8", "#dcd0f5", "#c5e9d6"]; // butter, lilac, mint: the logo
const LILAC = DOTS[1];

export const alt = `${SITE_NAME}: seven AI agents that turn a ticket into a tested pull request`;
export const size = { width: 1200, height: 630 };
export const contentType = "image/png";

export default function Image() {
  return new ImageResponse(
    <div
      style={{
        width: "100%",
        height: "100%",
        display: "flex",
        padding: 64,
        background: CANVAS,
        color: INK,
      }}
    >
      <div
        style={{
          flex: 1,
          display: "flex",
          flexDirection: "column",
          justifyContent: "space-between",
          padding: 64,
          background: SURFACE,
          border: `3px solid ${INK}`,
          borderRadius: 48,
          boxShadow: `12px 12px 0 ${LILAC}`,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 24, fontSize: 44 }}>
          <div style={{ display: "flex" }}>
            {DOTS.map((dot, i) => (
              <div
                key={dot}
                style={{
                  width: 56,
                  height: 56,
                  marginLeft: i === 0 ? 0 : -18,
                  borderRadius: 28,
                  border: `3px solid ${INK}`,
                  background: dot,
                }}
              />
            ))}
          </div>
          <span style={{ fontWeight: 700 }}>{SITE_NAME}</span>
        </div>
        <div style={{ display: "flex", flexWrap: "wrap", fontSize: 76, lineHeight: 1.1 }}>
          <span>Seven AI agents that turn a ticket into a&nbsp;</span>
          <span style={{ background: LILAC, borderRadius: 16, padding: "0 12px" }}>tested</span>
          <span>&nbsp;pull request.</span>
        </div>
      </div>
    </div>,
    size,
  );
}
