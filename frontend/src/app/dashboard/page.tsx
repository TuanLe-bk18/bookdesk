"use client";

import { DollarSign, Cpu, Globe, TrendingDown, FileText, Loader2, ArrowRight, Brain } from "lucide-react";
import Link from "next/link";
import { Card, CardHeader, CardContent } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { StatCard } from "@/components/ui/stat-card";
import {
  useCostOverview,
  useProviderCosts,
  useJobs,
  useCostByFile,
  useCostByModel,
  useAllSettings,
} from "@/lib/api/hooks";
import {
  DEFAULT_USD_TO_VND_ESTIMATE_RATE,
  estimateVndFromUsd,
  formatCost,
  formatNumber,
  formatDate,
  statusVariant,
} from "@/lib/utils";
import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
  PieChart,
  Pie,
  Cell,
  Legend,
} from "recharts";
import { useLocale } from "@/lib/i18n";

const CHART_COLORS = [
  "rgb(35,131,226)",
  "rgb(15,123,108)",
  "rgb(203,145,47)",
  "rgb(144,101,176)",
  "rgb(217,115,13)",
  "rgb(193,76,138)",
  "rgb(159,107,83)",
];

const TOOLTIP_STYLE: React.CSSProperties = {
  background: "var(--bg-primary)",
  border: "1px solid var(--border-default)",
  borderRadius: "var(--radius-md)",
  fontSize: "13px",
  color: "var(--fg-primary)",
};

export default function DashboardPage() {
  const { data: overview } = useCostOverview();
  const { data: providers } = useProviderCosts();
  const { data: jobsData } = useJobs({ limit: 20 });
  const { data: fileCosts } = useCostByFile(50);
  const { data: modelCosts } = useCostByModel();
  const { data: allSettings } = useAllSettings();
  const { t } = useLocale();

  const allJobs = jobsData?.jobs || [];
  const activeJobs = allJobs.filter((j) => j.status === "processing" || j.status === "pending");
  const recentCompleted = allJobs.filter((j) => j.status === "completed").slice(0, 5);

  const activeProvider = (allSettings?.general?.provider as string) || "gemini";
  const activeModel = (allSettings?.general?.model as string) || "gemini-3.8-flash";
  const activeThinking = (allSettings?.general?.thinking_level as string) || "high";
  const providerLabel = activeProvider === "gemini" ? "Google Cloud Vertex AI" : activeProvider.toUpperCase();

  const providerList = Array.isArray(providers)
    ? providers.map((p) => ({
        ...p,
        cost_usd: p.cost_usd ?? (p as unknown as { total_cost_usd?: number }).total_cost_usd ?? 0,
        calls: p.calls ?? (p as unknown as { total_calls?: number }).total_calls ?? 0,
        tokens: (p as unknown as { total_tokens?: number }).total_tokens ?? (
          ((p as unknown as { total_input_tokens?: number }).total_input_tokens ?? 0) +
          ((p as unknown as { total_output_tokens?: number }).total_output_tokens ?? 0)
        ),
      }))
    : [];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1>{t.dashboard.title}</h1>
        <div
          className="text-xs px-3 py-1.5 rounded-full font-medium flex items-center gap-2"
          style={{
            background: "rgba(35, 131, 226, 0.1)",
            color: "var(--color-notion-blue)",
            border: "1px solid rgba(35, 131, 226, 0.25)",
          }}
        >
          <span className="w-2 h-2 rounded-full bg-blue-500 animate-pulse" />
          <span>{providerLabel} &bull; {activeModel} (Thinking: {activeThinking.charAt(0).toUpperCase() + activeThinking.slice(1)})</span>
        </div>
      </div>

      {/* Overview Stats */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <StatCard
          label="Ước tính tiêu thụ API"
          value={`${formatCost(overview?.total_cost_usd || 0)} (~${estimateVndFromUsd(overview?.total_cost_usd, overview?.usd_to_vnd_rate).toLocaleString("vi-VN")} ₫)`}
          icon={DollarSign}
        />
        <StatCard
          label={t.dashboard.totalCalls}
          value={`${formatNumber(overview?.total_calls || 0)} lượt gọi`}
          icon={Cpu}
        />
        <StatCard
          label="Ước tính API / lượt"
          value={`${formatCost(overview?.avg_cost_per_call || 0)}/lượt (~${estimateVndFromUsd(overview?.avg_cost_per_call, overview?.usd_to_vnd_rate).toLocaleString("vi-VN")} ₫)`}
          icon={TrendingDown}
        />
        <StatCard
          label="Tổng Token đã xử lý"
          value={`${((overview?.total_tokens || 0) / 1_000_000).toFixed(2)}M tokens`}
          icon={Globe}
        />
      </div>

      <p className="text-xs -mt-2" style={{ color: "var(--fg-tertiary)" }}>
        Chi phí là ước tính tiêu thụ API sau giảm giá model, trước credits và thanh toán thẻ. Quy đổi VND dùng {(overview?.usd_to_vnd_rate ?? DEFAULT_USD_TO_VND_ESTIMATE_RATE).toLocaleString("vi-VN")} đ/USD, chỉ để tham khảo. {overview?.historical_cost_unverified && "Tổng có bản ghi cũ hoặc thiếu dữ liệu chưa đối soát."}
      </p>

      {/* Active Jobs */}
      {activeJobs.length > 0 && (
        <Card>
          <CardHeader>
            <div className="flex items-center justify-between">
              <h3 className="text-[15px] font-semibold">{t.dashboard.activeJobs || "Active Jobs"}</h3>
              <Link href="/jobs?status=processing" className="text-xs no-underline" style={{ color: "var(--color-notion-blue)" }}>
                {t.dashboard.viewAll || "View all"} <ArrowRight className="w-3 h-3 inline" />
              </Link>
            </div>
          </CardHeader>
          <CardContent className="space-y-3">
            {activeJobs.map((job) => (
              <Link key={job.id} href={`/jobs/${job.id}`} className="block no-underline">
                <div className="flex items-center gap-3">
                  <Loader2 className="w-4 h-4 animate-spin shrink-0" style={{ color: "var(--color-notion-blue)" }} strokeWidth={1.5} />
                  <div className="flex-1 min-w-0">
                    <p className="text-sm font-medium truncate" style={{ color: "var(--fg-primary)" }}>
                      {job.source_filename || job.id}
                    </p>
                    <div className="mt-1 h-1.5 overflow-hidden" style={{ background: "var(--bg-secondary)", borderRadius: "var(--radius-sm)" }}>
                      <div className="h-full transition-all duration-500" style={{ width: `${job.progress || 0}%`, background: "var(--color-notion-blue)", borderRadius: "var(--radius-sm)" }} />
                    </div>
                  </div>
                  <span className="text-xs shrink-0" style={{ color: "var(--fg-tertiary)" }}>{job.progress || 0}%</span>
                </div>
              </Link>
            ))}
          </CardContent>
        </Card>
      )}

      {/* Recent Completed */}
      {recentCompleted.length > 0 && (
        <Card>
          <CardHeader>
            <div className="flex items-center justify-between">
              <h3 className="text-[15px] font-semibold">{t.dashboard.recentJobs || "Recent Jobs"}</h3>
              <Link href="/jobs" className="text-xs no-underline" style={{ color: "var(--color-notion-blue)" }}>
                {t.dashboard.viewAll || "View all"} <ArrowRight className="w-3 h-3 inline" />
              </Link>
            </div>
          </CardHeader>
          <CardContent className="space-y-2">
            {recentCompleted.map((job) => (
              <Link key={job.id} href={`/jobs/${job.id}`} className="block no-underline">
                <div className="flex items-center justify-between py-1.5 transition-colors duration-100" style={{ borderBottom: "1px solid var(--border-default)" }}>
                  <div className="flex items-center gap-2 min-w-0">
                    <FileText className="w-4 h-4 shrink-0" style={{ color: "var(--fg-icon)" }} strokeWidth={1.5} />
                    <span className="text-sm truncate" style={{ color: "var(--fg-primary)" }}>{job.source_filename || job.id}</span>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    <Badge variant={statusVariant(job.status)}>{job.status}</Badge>
                    <span className="text-xs" style={{ color: "var(--fg-tertiary)" }}>{formatDate(job.created_at)}</span>
                  </div>
                </div>
              </Link>
            ))}
          </CardContent>
        </Card>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        {/* Provider Cost Chart */}
        <Card>
          <CardHeader>
            <h3 className="text-[15px] font-semibold">Ước tính tiêu thụ API theo nhà cung cấp</h3>
          </CardHeader>
          <CardContent>
            {providerList.length > 0 ? (
              <ResponsiveContainer width="100%" height={250}>
                <PieChart>
                  <Pie
                    data={providerList.map((p) => ({
                      name: p.provider,
                      value: p.cost_usd,
                    }))}
                    cx="50%"
                    cy="50%"
                    outerRadius={80}
                    dataKey="value"
                    label={({ name, value }) =>
                      `${name ?? ""}: ${formatCost(value as number)}`
                    }
                  >
                    {providerList.map((_, i) => (
                      <Cell
                        key={i}
                        fill={CHART_COLORS[i % CHART_COLORS.length]}
                      />
                    ))}
                  </Pie>
                  <Tooltip
                    formatter={(v) => formatCost(v as number)}
                    contentStyle={TOOLTIP_STYLE}
                  />
                  <Legend />
                </PieChart>
              </ResponsiveContainer>
            ) : (
              <p
                className="text-center py-8 text-sm"
                style={{ color: "var(--fg-tertiary)" }}
              >
                {t.dashboard.noData}
              </p>
            )}
          </CardContent>
        </Card>

        {/* Model & Thinking Cost Chart */}
        <Card>
          <CardHeader>
            <h3 className="text-[15px] font-semibold flex items-center gap-2">
              <Brain className="w-4 h-4" style={{ color: "var(--color-notion-purple)" }} />
              Ước tính tiêu thụ API theo Model &amp; Thinking
            </h3>
          </CardHeader>
          <CardContent>
            {modelCosts && modelCosts.length > 0 ? (
              <ResponsiveContainer width="100%" height={250}>
                <BarChart data={modelCosts.map((m) => ({
                  name: `${m.model} (${m.thinking_level})`,
                  cost_usd: m.cost_usd,
                }))}>
                  <XAxis
                    dataKey="name"
                    tick={{ fontSize: 11 }}
                  />
                  <YAxis tickFormatter={(v) => formatCost(v)} />
                  <Tooltip
                    formatter={(v) => formatCost(v as number)}
                    contentStyle={TOOLTIP_STYLE}
                  />
                  <Bar
                    dataKey="cost_usd"
                    fill="rgb(144,101,176)"
                    radius={[4, 4, 0, 0]}
                  />
                </BarChart>
              </ResponsiveContainer>
            ) : (
              <p
                className="text-center py-8 text-sm"
                style={{ color: "var(--fg-tertiary)" }}
              >
                {t.dashboard.noData}
              </p>
            )}
          </CardContent>
        </Card>
      </div>

      {/* Provider Details Table */}
      {providerList.length > 0 && (
        <Card>
          <CardHeader>
            <h3 className="text-[15px] font-semibold">{t.dashboard.providerDetails}</h3>
          </CardHeader>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr style={{ background: "var(--bg-secondary)" }}>
                  <th
                    className="text-left px-5 py-3 font-medium"
                    style={{ color: "var(--fg-secondary)" }}
                  >
                    {t.dashboard.provider}
                  </th>
                  <th
                    className="text-right px-5 py-3 font-medium"
                    style={{ color: "var(--fg-secondary)" }}
                  >
                    Ước tính API (USD)
                  </th>
                  <th
                    className="text-right px-5 py-3 font-medium"
                    style={{ color: "var(--fg-secondary)" }}
                  >
                    {t.dashboard.calls}
                  </th>
                  <th
                    className="text-right px-5 py-3 font-medium"
                    style={{ color: "var(--fg-secondary)" }}
                  >
                    {t.dashboard.tokens}
                  </th>
                  <th
                    className="text-right px-5 py-3 font-medium"
                    style={{ color: "var(--fg-secondary)" }}
                  >
                    {t.dashboard.avgQuality}
                  </th>
                </tr>
              </thead>
              <tbody>
                {providerList.map((p) => (
                  <tr
                    key={p.provider}
                    className="transition-colors duration-100"
                    style={{
                      borderBottom: "1px solid var(--border-default)",
                    }}
                    onMouseEnter={(e) =>
                      (e.currentTarget.style.background =
                        "var(--bg-hover)")
                    }
                    onMouseLeave={(e) =>
                      (e.currentTarget.style.background = "transparent")
                    }
                  >
                    <td
                      className="px-5 py-3 font-medium capitalize"
                      style={{ color: "var(--fg-primary)" }}
                    >
                      {p.provider}
                    </td>
                    <td
                      className="px-5 py-3 text-right"
                      style={{ color: "var(--fg-primary)" }}
                    >
                      {formatCost(p.cost_usd)}
                    </td>
                    <td
                      className="px-5 py-3 text-right"
                      style={{ color: "var(--fg-primary)" }}
                    >
                      {formatNumber(p.calls)}
                    </td>
                    <td
                      className="px-5 py-3 text-right"
                      style={{ color: "var(--fg-primary)" }}
                    >
                      {formatNumber(p.tokens)}
                    </td>
                    <td
                      className="px-5 py-3 text-right"
                      style={{ color: "var(--fg-primary)" }}
                    >
                      {(p.avg_quality * 100).toFixed(0)}%
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {/* Model & Thinking Level Breakdown */}
      {modelCosts && modelCosts.length > 0 && (
        <Card>
          <CardHeader>
            <div className="flex items-center justify-between">
              <h3 className="text-[15px] font-semibold flex items-center gap-2">
                <Brain className="w-4 h-4" style={{ color: "var(--color-notion-purple)" }} />
                Ước tính tiêu thụ API theo Model &amp; Thinking Level
              </h3>
              <span className="text-xs" style={{ color: "var(--fg-tertiary)" }}>
                {modelCosts.length} cấu hình model
              </span>
            </div>
          </CardHeader>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr style={{ background: "var(--bg-secondary)" }}>
                  <th className="text-left px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>Model &amp; Thinking</th>
                  <th className="text-right px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>Lượt gọi</th>
                  <th className="text-right px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>Input Tokens</th>
                  <th className="text-right px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>Thinking Tokens</th>
                  <th className="text-right px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>Output Tokens</th>
                  <th className="text-right px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>Tổng Tokens</th>
                  <th className="text-right px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>Ước tính API (USD)</th>
                  <th className="text-right px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>Ước tính VND</th>
                </tr>
              </thead>
              <tbody>
                {modelCosts.map((m) => (
                  <tr
                    key={m.key}
                    className="transition-colors duration-100"
                    style={{ borderBottom: "1px solid var(--border-default)" }}
                  >
                    <td className="px-5 py-3 font-medium" style={{ color: "var(--fg-primary)" }}>
                      <div className="flex items-center gap-2">
                        <span>{m.model}</span>
                        <Badge variant="info" className="text-[11px] py-0">
                          Thinking: {m.thinking_level}
                        </Badge>
                      </div>
                    </td>
                    <td className="px-5 py-3 text-right" style={{ color: "var(--fg-primary)" }}>
                      {formatNumber(m.calls)}
                    </td>
                    <td className="px-5 py-3 text-right" style={{ color: "var(--fg-secondary)" }}>
                      {formatNumber(m.input_tokens)}
                    </td>
                    <td className="px-5 py-3 text-right font-mono text-purple-600 dark:text-purple-400">
                      {formatNumber(m.thinking_tokens)}
                    </td>
                    <td className="px-5 py-3 text-right" style={{ color: "var(--fg-secondary)" }}>
                      {formatNumber(m.output_tokens)}
                    </td>
                    <td className="px-5 py-3 text-right font-medium" style={{ color: "var(--fg-primary)" }}>
                      {formatNumber(m.total_tokens)}
                    </td>
                    <td className="px-5 py-3 text-right font-medium" style={{ color: "var(--fg-primary)" }}>
                      {formatCost(m.cost_usd)}
                    </td>
                    <td className="px-5 py-3 text-right font-semibold text-emerald-600 dark:text-emerald-400">
                      ~{estimateVndFromUsd(m.cost_usd, overview?.usd_to_vnd_rate).toLocaleString("vi-VN")} ₫
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {/* File Cost Breakdown */}
      {fileCosts && fileCosts.length > 0 && (
        <Card>
          <CardHeader>
            <div className="flex items-center justify-between">
              <h3 className="text-[15px] font-semibold flex items-center gap-2">
                <FileText className="w-4 h-4" style={{ color: "var(--color-notion-blue)" }} />
                Ước tính tiêu thụ API theo từng File đã dịch
              </h3>
              <span className="text-xs" style={{ color: "var(--fg-tertiary)" }}>
                {(fileCosts || []).filter((f) => f.total_tokens > 0 || f.status === "complete" || f.status === "processing").length} tài liệu
              </span>
            </div>
          </CardHeader>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr style={{ background: "var(--bg-secondary)" }}>
                  <th className="text-left px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>File</th>
                  <th className="text-left px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>Model</th>
                  <th className="text-right px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>Input / Output</th>
                  <th className="text-right px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>Thinking Tokens</th>
                  <th className="text-right px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>Tổng Token</th>
                  <th className="text-right px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>Ước tính API (USD)</th>
                  <th className="text-right px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>Ước tính VND</th>
                  <th className="text-center px-5 py-3 font-medium" style={{ color: "var(--fg-secondary)" }}>Trạng thái</th>
                </tr>
              </thead>
              <tbody>
                {(fileCosts || [])
                  .filter((f) => f.total_tokens > 0 || f.status === "complete" || f.status === "processing")
                  .map((f) => (
                  <tr
                    key={f.job_id}
                    className="transition-colors duration-100"
                    style={{ borderBottom: "1px solid var(--border-default)" }}
                  >
                    <td className="px-5 py-3 font-medium" style={{ color: "var(--fg-primary)" }}>
                      <Link href={`/jobs/${f.job_id}`} className="hover:underline flex items-center gap-1.5" style={{ color: "var(--color-notion-blue)" }}>
                        <FileText className="w-3.5 h-3.5 shrink-0" />
                        <span className="truncate max-w-[200px]">{f.filename || f.job_id}</span>
                      </Link>
                    </td>
                    <td className="px-5 py-3" style={{ color: "var(--fg-secondary)" }}>
                      <div className="flex flex-col">
                        <span className="text-xs font-medium">{f.model}</span>
                        <span className="text-[11px] text-purple-500">Thinking: {f.thinking_level}</span>
                      </div>
                    </td>
                    <td className="px-5 py-3 text-right text-xs" style={{ color: "var(--fg-secondary)" }}>
                      {formatNumber(f.input_tokens)} / {formatNumber(f.output_tokens)}
                    </td>
                    <td className="px-5 py-3 text-right font-mono text-xs text-purple-600 dark:text-purple-400">
                      {formatNumber(f.thinking_tokens)}
                    </td>
                    <td className="px-5 py-3 text-right font-medium" style={{ color: "var(--fg-primary)" }}>
                      {formatNumber(f.total_tokens)}
                    </td>
                    <td className="px-5 py-3 text-right font-medium" style={{ color: "var(--fg-primary)" }}>
                      {f.pricing_unknown ? "Chưa đủ dữ liệu" : `${formatCost(f.cost_usd)}${f.historical_cost_unverified ? " *" : ""}`}
                    </td>
                    <td className="px-5 py-3 text-right font-semibold text-emerald-600 dark:text-emerald-400">
                      {f.pricing_unknown ? "—" : `~${estimateVndFromUsd(f.cost_usd, f.usd_to_vnd_rate).toLocaleString("vi-VN")} ₫`}
                    </td>
                    <td className="px-5 py-3 text-center">
                      <Badge variant={statusVariant(f.status)}>{f.status}</Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  );
}
