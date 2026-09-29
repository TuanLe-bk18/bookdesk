"use client";

import { use, useEffect, useRef, useState } from "react";
import {
  Download,
  FileText,
  Shield,
  Route,
  CheckCircle,
  LayoutGrid,
  ArrowLeft,
  ArrowRight,
  AlertTriangle,
  Clock,
  BookOpen,
  XCircle,
  RotateCcw,
  Copy,
  Share2,
  Brain,
  ExternalLink,
  Check,
  Upload,
} from "lucide-react";
import Link from "next/link";
import { Card, CardHeader, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { QueryError } from "@/components/ui/query-error";
import { API_BASE } from "@/lib/api/config";
import { useJob, useCancelJob, useRestartJob, useSubmitFallbackDecision } from "@/lib/api/hooks";
import { jobs as jobsApi } from "@/lib/api/client";
import {
  DEFAULT_USD_TO_VND_ESTIMATE_RATE,
  estimateVndFromUsd,
  formatDate,
  statusVariant,
  formatCost,
  formatNumber,
} from "@/lib/utils";
import { useLocale } from "@/lib/i18n";

function DownloadButton({ jobId, format, filename }: { jobId: string; format: string; filename: string }) {
  const handleDownload = async (e: React.MouseEvent) => {
    e.preventDefault();
    try {
      await jobsApi.download(jobId, format, filename);
    } catch {
      // Download failed
    }
  };

  return (
    <button
      onClick={handleDownload}
      className="flex items-center justify-between p-3 no-underline transition-colors duration-100 w-full text-left"
      style={{
        borderRadius: "var(--radius-md)",
        border: "1px solid var(--border-default)",
      }}
      onMouseEnter={(e) => (e.currentTarget.style.background = "var(--bg-hover)")}
      onMouseLeave={(e) => (e.currentTarget.style.background = "transparent")}
    >
      <div className="flex items-center gap-3">
        <FileText className="w-5 h-5" style={{ color: "var(--fg-icon)" }} strokeWidth={1.5} />
        <div>
          <p className="text-sm font-medium" style={{ color: "var(--fg-primary)" }}>
            {format === "editorial"
              ? "Gói biên tập song ngữ · ChatGPT web"
              : format.startsWith("editorial_revision_")
                ? `Bản đã biên tập · ${filename}`
                : filename}
          </p>
          <p className="text-xs" style={{ color: "var(--fg-tertiary)" }}>
            {format === "editorial"
              ? "ZIP · Nguyên tác, bản nháp, từng phần để biên tập và sổ quy ước"
              : format.startsWith("editorial_revision_")
                ? "Bản nhập từ gói biên tập · Chưa xác minh chất lượng"
                : format.toUpperCase()}
          </p>
        </div>
      </div>
      <Download className="w-4 h-4" style={{ color: "var(--color-notion-blue)" }} strokeWidth={1.5} />
    </button>
  );
}

export default function JobDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const { data: job, isLoading, isError, error, refetch } = useJob(id);
  const { t, locale } = useLocale();
  const cancelJob = useCancelJob();
  const restartJob = useRestartJob();
  const submitFallbackDecision = useSubmitFallbackDecision();
  const editorialImportInputRef = useRef<HTMLInputElement>(null);
  const [editorialImporting, setEditorialImporting] = useState(false);
  const [editorialImportError, setEditorialImportError] = useState<string | null>(null);
  const [editorialImportWarnings, setEditorialImportWarnings] = useState<string[]>([]);

  const importEditorialBundle = async (file?: File) => {
    if (!file) return;
    setEditorialImporting(true);
    setEditorialImportError(null);
    setEditorialImportWarnings([]);
    try {
      const result = await jobsApi.importEditorial(id, file);
      setEditorialImportWarnings(result.warnings || []);
      await refetch();
    } catch (err) {
      setEditorialImportError(err instanceof Error ? err.message : "Không thể nhập gói biên tập");
    } finally {
      setEditorialImporting(false);
      if (editorialImportInputRef.current) editorialImportInputRef.current.value = "";
    }
  };

  // Browser notification on job completion/failure
  const prevStatusRef = useRef<string | undefined>(undefined);
  useEffect(() => {
    const prev = prevStatusRef.current;
    const curr = job?.status;
    prevStatusRef.current = curr;
    if (!prev || !curr) return;
    const wasActive = prev === "processing" || prev === "pending";
    const isTerminal = curr === "completed" || curr === "failed";
    if (wasActive && isTerminal && typeof Notification !== "undefined" && Notification.permission === "granted") {
      const title = curr === "completed" ? "Translation Complete" : "Translation Failed";
      const body = job?.source_filename || "Your translation job has finished";
      new Notification(title, { body });
    }
  }, [job?.status, job?.source_filename]);

  // Request notification permission on mount
  useEffect(() => {
    if (typeof Notification !== "undefined" && Notification.permission === "default") {
      Notification.requestPermission();
    }
  }, []);

  if (isLoading) {
    return (
      <div className="space-y-4">
        <div className="h-8 w-64 skeleton" />
        <div className="h-40 skeleton" />
      </div>
    );
  }

  if (isError) {
    return <QueryError error={error} onRetry={() => refetch()} />;
  }

  if (!job) {
    return <p style={{ color: "var(--fg-tertiary)" }}>{t.jobs.notFound}</p>;
  }

  // Derive outputs from V2 output_paths
  const outputs = job.status === "completed" && job._outputPaths
    ? Object.entries(job._outputPaths).map(([format, path]) => ({
        filename: path.split("/").pop() || `output.${format}`,
        format,
        download_url: jobsApi.getDownloadUrl(id, format),
      }))
    : [];

  // Grade colors
  const GRADE_COLORS: Record<string, string> = {
    A: "var(--color-notion-green)",
    B: "var(--color-notion-blue)",
    C: "var(--color-notion-yellow)",
    D: "var(--color-notion-orange)",
    F: "var(--color-notion-red)",
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div>
        <Link
          href="/jobs"
          className="text-sm flex items-center gap-1 mb-2 no-underline"
          style={{ color: "var(--fg-secondary)" }}
        >
          <ArrowLeft className="w-3 h-3" /> {t.jobs.backToJobs}
        </Link>
        <div className="flex items-start justify-between">
          <div>
            <h1 className="flex items-center gap-2">
              <FileText
                className="w-6 h-6"
                style={{ color: "var(--fg-icon)" }}
                strokeWidth={1.5}
              />
              {job.source_filename}
            </h1>
            <p className="mt-1" style={{ color: "var(--fg-secondary)" }}>
              {job.source_language}&rarr;{job.target_language} &middot;{" "}
              {job.output_format} &middot; {formatDate(job.created_at)}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Badge variant={statusVariant(job.status)}>
              {job.status === "processing" && (
                <Clock className="w-3 h-3 inline mr-1" strokeWidth={1.5} />
              )}
              {job.status}
            </Badge>
            {(job.status === "processing" || job.status === "pending") && (
              <Button
                variant="ghost"
                size="sm"
                onClick={() => cancelJob.mutate(id)}
                disabled={cancelJob.isPending}
                loading={cancelJob.isPending}
              >
                <XCircle className="w-4 h-4 mr-1" strokeWidth={1.5} />
                {t.jobs.cancel || "Cancel"}
              </Button>
            )}
            {(job.status === "failed" || job.status === "cancelled") && (
              <Button
                variant="ghost"
                size="sm"
                onClick={() => restartJob.mutate(id)}
                disabled={restartJob.isPending}
                loading={restartJob.isPending}
              >
                <RotateCcw className="w-4 h-4 mr-1" strokeWidth={1.5} />
                {t.jobs.restart || "Restart"}
              </Button>
            )}
            {job.status === "completed" && (
              <>
                <Link
                  href={`/translate?source=${encodeURIComponent(job.source_language)}&target=${encodeURIComponent(job.target_language)}&format=${encodeURIComponent(job.output_format)}`}
                >
                  <Button variant="ghost" size="sm">
                    <Copy className="w-4 h-4 mr-1" strokeWidth={1.5} />
                    {t.jobs.clone || "Clone"}
                  </Button>
                </Link>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={async () => {
                    const url = window.location.href;
                    if (navigator.share) {
                      await navigator.share({ title: job.source_filename || job.id, url });
                    } else {
                      await navigator.clipboard.writeText(url);
                    }
                  }}
                >
                  <Share2 className="w-4 h-4 mr-1" strokeWidth={1.5} />
                  {t.jobs.share || "Share"}
                </Button>
              </>
            )}
          </div>
        </div>
      </div>

      {/* Fallback Model Approval Alert / Modal */}
      {job.pending_quota && job.status === "processing" && (
        <Card><CardContent className="space-y-2">
          <p className="font-medium">{locale === "vi" ? "Đang chờ quota" : "Waiting for quota"}</p>
          <p className="text-sm">{locale === "vi" ? "Tự kiểm tra lại vào: " : "Next automatic check: "}{new Date(job.pending_quota.retry_at * 1000).toLocaleString()}</p>
          <p className="text-xs">{locale === "vi" ? "Các đoạn đã hoàn thành được giữ lại. Có thể hủy job nếu không muốn chờ." : "Completed chunks are retained. Cancel the job if you do not want to wait."}</p>
        </CardContent></Card>
      )}
      {(job.status === "waiting_approval" || !!job.pending_fallback) && job.pending_fallback && (
        <Card
          className="border-2 shadow-md animate-in fade-in slide-in-from-top-2"
          style={{
            borderColor: "var(--color-notion-yellow, #e9a23b)",
            background: "rgba(233, 162, 59, 0.08)",
          }}
        >
          <CardContent className="p-5 space-y-4">
            <div className="flex items-start gap-3">
              <div
                className="p-2 rounded-full shrink-0"
                style={{
                  background: "rgba(233, 162, 59, 0.2)",
                  color: "var(--color-notion-yellow, #d97706)",
                }}
              >
                <AlertTriangle className="w-5 h-5" strokeWidth={2} />
              </div>
              <div className="space-y-1">
                <h3 className="text-sm font-bold" style={{ color: "var(--fg-primary)" }}>
                  ⚠️ Yêu cầu phê duyệt: Model chính bị giới hạn tần suất (Rate Limit 429)
                </h3>
                <p className="text-xs" style={{ color: "var(--fg-secondary)" }}>
                  Model chính <strong>{job.pending_fallback.current_model}</strong> đã thử lại tối đa 4 lần nhưng API tạm thời quá tải. Quá trình dịch đang được tạm dừng để bảo vệ chi phí của bạn.
                </p>
              </div>
            </div>

            <div
              className="grid grid-cols-1 sm:grid-cols-2 gap-3 p-3 rounded-md text-xs"
              style={{
                background: "var(--bg-primary)",
                border: "1px solid var(--border-default)",
              }}
            >
              <div>
                <span className="block" style={{ color: "var(--fg-tertiary)" }}>Model đang dùng:</span>
                <span className="font-semibold text-sm" style={{ color: "var(--color-notion-blue)" }}>
                  {job.pending_fallback.current_model}
                </span>
                <span className="block mt-0.5" style={{ color: "var(--fg-tertiary)" }}>
                  (Model ưu tiên • Chi phí thấp nhất)
                </span>
              </div>
              <div>
                <span className="block" style={{ color: "var(--fg-tertiary)" }}>Model đề xuất chuyển sang:</span>
                <span className="font-semibold text-sm" style={{ color: "var(--color-notion-yellow, #d97706)" }}>
                  {job.pending_fallback.candidate_model}
                </span>
                <span className="block mt-0.5" style={{ color: "var(--fg-tertiary)" }}>
                  (Dự phòng • Giúp tiếp tục dịch ngay)
                </span>
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
              <Button
                variant="ghost"
                size="sm"
                onClick={() => submitFallbackDecision.mutate({ jobId: id, action: "cancel" })}
                disabled={submitFallbackDecision.isPending}
                style={{ color: "var(--color-notion-red)" }}
              >
                <XCircle className="w-4 h-4 mr-1.5" strokeWidth={1.5} />
                Hủy dịch
              </Button>
              <Button
                variant="secondary"
                size="sm"
                onClick={() => submitFallbackDecision.mutate({ jobId: id, action: "retry" })}
                disabled={submitFallbackDecision.isPending}
                loading={submitFallbackDecision.isPending}
              >
                <RotateCcw className="w-4 h-4 mr-1.5" strokeWidth={1.5} />
                Thử lại với {job.pending_fallback.current_model}
              </Button>
              <Button
                variant="primary"
                size="sm"
                onClick={() =>
                  submitFallbackDecision.mutate({
                    jobId: id,
                    action: "approve",
                    model: job.pending_fallback?.candidate_model,
                  })
                }
                disabled={submitFallbackDecision.isPending}
                loading={submitFallbackDecision.isPending}
                style={{
                  background: "var(--color-notion-yellow, #d97706)",
                  borderColor: "var(--color-notion-yellow, #d97706)",
                  color: "#ffffff",
                }}
              >
                <Check className="w-4 h-4 mr-1.5" strokeWidth={1.5} />
                Chấp nhận chuyển sang {job.pending_fallback.candidate_model}
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Progress */}
      {(job.status === "processing" || job.status === "pending" || job.status === "waiting_approval") && (
        <Card className="px-5 py-4">
          <div className="flex items-center justify-between mb-2">
            <span
              className="text-sm font-medium"
              style={{ color: "var(--fg-primary)" }}
            >
              {job._currentStage || t.jobs.processing}
            </span>
            <div className="flex items-center gap-3">
              {job.progress > 2 && job.created_at && (() => {
                const elapsed = (Date.now() - new Date(job.created_at).getTime()) / 1000;
                const totalEstimate = elapsed / (job.progress / 100);
                const remaining = Math.max(0, totalEstimate - elapsed);
                const mins = Math.floor(remaining / 60);
                const secs = Math.floor(remaining % 60);
                const eta = mins > 0 ? `~${mins}m ${secs}s` : `~${secs}s`;
                return (
                  <span className="text-xs" style={{ color: "var(--fg-tertiary)" }}>
                    {eta} {t.jobs.remaining || "remaining"}
                  </span>
                );
              })()}
              <span
                className="text-sm"
                style={{ color: "var(--fg-secondary)" }}
              >
                {Math.round(job.progress)}%
              </span>
            </div>
          </div>
          <div
            className="h-2 overflow-hidden"
            style={{
              background: "var(--bg-secondary)",
              borderRadius: "var(--radius-sm)",
            }}
          >
            <div
              className="h-full transition-all duration-1000"
              style={{
                width: `${job.progress}%`,
                background: "var(--color-notion-blue)",
                borderRadius: "var(--radius-sm)",
              }}
            />
          </div>
        </Card>
      )}

      {/* Completed Summary */}
      {job.status === "completed" && job._qualityLevel && (
        <Card className="px-5 py-4">
          <div className="flex items-center gap-3">
            <CheckCircle
              className="w-5 h-5"
              style={{ color: "var(--color-notion-green)" }}
              strokeWidth={1.5}
            />
            <div>
              <p className="text-sm font-medium" style={{ color: "var(--fg-primary)" }}>
                {t.jobs.translationComplete}
              </p>
              <p className="text-xs" style={{ color: "var(--fg-secondary)" }}>
                {t.jobs.quality}: <span className="capitalize">{job._qualityLevel}</span>
                {job._qualityScore !== undefined && ` (${Math.round(job._qualityScore * 100)}%)`}
              </p>
            </div>
          </div>
        </Card>
      )}

      {/* Error */}
      {job.status === "failed" && job.error && (
        <Card className="px-5 py-4">
          <div className="flex items-center gap-3">
            <AlertTriangle
              className="w-5 h-5"
              style={{ color: "var(--color-notion-red)" }}
              strokeWidth={1.5}
            />
            <div>
              <p className="text-sm font-medium" style={{ color: "var(--fg-primary)" }}>
                {t.jobs.translationFailed}
              </p>
              <p className="text-xs" style={{ color: "var(--color-notion-red)" }}>
                {job.error}
              </p>
            </div>
          </div>
        </Card>
      )}

      {/* Quality Intelligence Grid */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {/* EQS */}
        {job.eqs && (
          <Card>
            <CardHeader>
              <h3 className="text-[15px] font-semibold flex items-center gap-2">
                <Shield
                  className="w-4 h-4"
                  style={{ color: "var(--color-notion-blue)" }}
                  strokeWidth={1.5}
                />
                {t.jobs.extractionQuality}
              </h3>
            </CardHeader>
            <CardContent>
              <div className="flex items-baseline gap-3">
                <span
                  className="text-3xl font-bold"
                  style={{
                    color:
                      GRADE_COLORS[job.eqs.grade] || "var(--fg-primary)",
                  }}
                >
                  {job.eqs.grade}
                </span>
                <span
                  className="text-sm"
                  style={{ color: "var(--fg-secondary)" }}
                >
                  {t.jobs.score}: {(job.eqs.score * 100).toFixed(0)}%
                </span>
              </div>
              <p
                className="mt-2 text-sm"
                style={{ color: "var(--fg-secondary)" }}
              >
                {job.eqs.recommendation}
              </p>
              <div className="mt-3 space-y-1.5">
                {Object.entries(job.eqs.signals || {}).map(
                  ([signal, value]) => (
                    <div
                      key={signal}
                      className="flex items-center gap-2 text-xs"
                    >
                      <span
                        className="w-24 capitalize"
                        style={{ color: "var(--fg-tertiary)" }}
                      >
                        {signal.replace("_", " ")}
                      </span>
                      <div
                        className="flex-1 h-1.5 overflow-hidden"
                        style={{
                          background: "var(--bg-secondary)",
                          borderRadius: "var(--radius-sm)",
                        }}
                      >
                        <div
                          className="h-full"
                          style={{
                            width: `${(value as number) * 100}%`,
                            background: "var(--color-notion-blue)",
                            borderRadius: "var(--radius-sm)",
                          }}
                        />
                      </div>
                    </div>
                  ),
                )}
              </div>
            </CardContent>
          </Card>
        )}

        {/* QAPR */}
        {job.qapr && (
          <Card>
            <CardHeader>
              <h3 className="text-[15px] font-semibold flex items-center gap-2">
                <Route
                  className="w-4 h-4"
                  style={{ color: "var(--color-notion-purple)" }}
                  strokeWidth={1.5}
                />
                {t.jobs.providerRouting}
              </h3>
            </CardHeader>
            <CardContent>
              <p
                className="text-lg font-semibold capitalize"
                style={{ color: "var(--fg-primary)" }}
              >
                {job.qapr.selected_provider}
              </p>
              <Badge variant="info" className="mt-1">
                {job.qapr.mode.replace("_", " ")}
              </Badge>
              <p
                className="mt-2 text-sm"
                style={{ color: "var(--fg-secondary)" }}
              >
                {job.qapr.reasoning}
              </p>
            </CardContent>
          </Card>
        )}

        {/* Consistency */}
        {job.consistency && (
          <Card>
            <CardHeader>
              <h3 className="text-[15px] font-semibold flex items-center gap-2">
                <CheckCircle
                  className="w-4 h-4"
                  style={{ color: "var(--color-notion-green)" }}
                  strokeWidth={1.5}
                />
                {t.jobs.consistencyCheck}
              </h3>
            </CardHeader>
            <CardContent>
              <div className="flex items-baseline gap-2">
                <span
                  className="text-2xl font-bold"
                  style={{ color: "var(--fg-primary)" }}
                >
                  {Math.round(job.consistency.score * 100)}%
                </span>
                <Badge
                  variant={job.consistency.passed ? "success" : "warning"}
                >
                  {job.consistency.passed ? t.jobs.passed : t.jobs.issuesFound}
                </Badge>
              </div>
              {job.consistency.issues?.length > 0 && (
                <div className="mt-3 space-y-1.5">
                  {job.consistency.issues.slice(0, 5).map((issue, i) => (
                    <div
                      key={i}
                      className="flex items-start gap-2 text-xs"
                    >
                      <AlertTriangle
                        className="w-3 h-3 mt-0.5 shrink-0"
                        strokeWidth={1.5}
                        style={{
                          color:
                            issue.severity === "high"
                              ? "var(--color-notion-red)"
                              : issue.severity === "medium"
                                ? "var(--color-notion-yellow)"
                                : "var(--fg-tertiary)",
                        }}
                      />
                      <span style={{ color: "var(--fg-secondary)" }}>
                        {issue.message}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>
        )}

        {/* Layout DNA */}
        {job.layout_dna && (
          <Card>
            <CardHeader>
              <h3 className="text-[15px] font-semibold flex items-center gap-2">
                <LayoutGrid
                  className="w-4 h-4"
                  style={{ color: "var(--color-notion-orange)" }}
                  strokeWidth={1.5}
                />
                {t.jobs.documentStructure}
              </h3>
            </CardHeader>
            <CardContent>
              <div className="grid grid-cols-3 gap-3 text-center">
                <div>
                  <p
                    className="text-2xl font-bold"
                    style={{ color: "var(--fg-primary)" }}
                  >
                    {job.layout_dna.total_regions}
                  </p>
                  <p
                    className="text-xs"
                    style={{ color: "var(--fg-tertiary)" }}
                  >
                    {t.jobs.regions}
                  </p>
                </div>
                <div>
                  <p
                    className="text-2xl font-bold"
                    style={{ color: "var(--fg-primary)" }}
                  >
                    {job.layout_dna.tables}
                  </p>
                  <p
                    className="text-xs"
                    style={{ color: "var(--fg-tertiary)" }}
                  >
                    {t.jobs.tables}
                  </p>
                </div>
                <div>
                  <p
                    className="text-2xl font-bold"
                    style={{ color: "var(--fg-primary)" }}
                  >
                    {job.layout_dna.formulas}
                  </p>
                  <p
                    className="text-xs"
                    style={{ color: "var(--fg-tertiary)" }}
                  >
                    {t.jobs.formulas}
                  </p>
                </div>
              </div>
            </CardContent>
          </Card>
        )}
      </div>

      {/* Read in App */}
      {job.status === "completed" && (
        <Link href={`/jobs/${id}/read`} className="block no-underline">
          <Card hover>
            <CardContent className="py-5">
              <div className="flex items-center gap-4">
                <div
                  className="w-10 h-10 flex items-center justify-center shrink-0"
                  style={{
                    borderRadius: "var(--radius-lg)",
                    background: "var(--accent-blue-bg)",
                  }}
                >
                  <BookOpen
                    className="w-5 h-5"
                    style={{ color: "var(--color-notion-blue)" }}
                    strokeWidth={1.5}
                  />
                </div>
                <div className="flex-1">
                  <h3
                    className="font-semibold text-[15px]"
                    style={{ color: "var(--fg-primary)" }}
                  >
                    {t.jobs.readInApp}
                  </h3>
                  <p
                    className="text-sm mt-0.5"
                    style={{ color: "var(--fg-tertiary)" }}
                  >
                    {t.jobs.readInAppDesc}
                  </p>
                </div>
                <ArrowRight
                  className="w-4 h-4 shrink-0"
                  style={{ color: "var(--fg-ghost)" }}
                  strokeWidth={1.5}
                />
              </div>
            </CardContent>
          </Card>
        </Link>
      )}

      {/* Per-format failures – a requested format that could not be produced */}
      {job._outputErrors && Object.keys(job._outputErrors).length > 0 && (
        <Card>
          <CardContent className="py-3 space-y-1">
            {Object.entries(job._outputErrors).map(([fmt, msg]) => (
              <p key={fmt} className="text-sm" style={{ color: "var(--color-notion-orange)" }}>
                ⚠ {fmt.toUpperCase()}: {msg}
              </p>
            ))}
          </CardContent>
        </Card>
      )}

      {/* Technical Parameters & API Usage Estimate */}
      {(job.usage_stats || job.technical_params || job.model) && (
        <Card>
          <CardHeader>
            <div className="flex items-center justify-between">
              <h3 className="text-[15px] font-semibold flex items-center gap-2">
                <Brain className="w-4 h-4" style={{ color: "var(--color-notion-purple)" }} strokeWidth={1.5} />
                Thông số kỹ thuật &amp; Ước tính tiêu thụ API
              </h3>
              <div className="flex items-center gap-2">
                {job.thinking_level && (
                  <Badge variant="info">
                    Thinking: {job.thinking_level}
                  </Badge>
                )}
                {job._outputPaths?.manifest && (
                  <a
                    href={`${API_BASE}/api/v2/jobs/${id}/download/manifest`}
                    target="_blank"
                    rel="noreferrer"
                    className="text-xs px-2.5 py-1 rounded flex items-center gap-1 font-medium transition-colors"
                    style={{
                      background: "var(--bg-secondary)",
                      color: "var(--color-notion-blue)",
                      border: "1px solid var(--border-default)",
                    }}
                  >
                    <span>Manifest JSON</span>
                    <ExternalLink className="w-3 h-3" />
                  </a>
                )}
              </div>
            </div>
          </CardHeader>
          <CardContent className="space-y-4">
            {/* Tokens & Cost Grid */}
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
              <div className="p-3 rounded-md" style={{ background: "var(--bg-secondary)" }}>
                <span className="text-xs" style={{ color: "var(--fg-tertiary)" }}>Model</span>
                <p className="text-sm font-semibold truncate mt-0.5" style={{ color: "var(--fg-primary)" }}>
                  {job.model || (job.technical_params?.model as string) || "gemini-3.8-flash"}
                </p>
                <span className="text-[11px] text-purple-500">
                  {job.provider || (job.technical_params?.provider as string) || "vertex-ai"}
                </span>
              </div>
              <div className="p-3 rounded-md" style={{ background: "var(--bg-secondary)" }}>
                <span className="text-xs" style={{ color: "var(--fg-tertiary)" }}>Thinking Tokens</span>
                <p className="text-sm font-semibold font-mono text-purple-600 dark:text-purple-400 mt-0.5">
                  {formatNumber(job.usage_stats?.total_thinking_tokens || 0)}
                </p>
                <span className="text-[11px]" style={{ color: "var(--fg-tertiary)" }}>
                  Total: {formatNumber(job.usage_stats?.total_tokens || 0)} tokens
                </span>
              </div>
              <div className="p-3 rounded-md" style={{ background: "var(--bg-secondary)" }}>
                <span className="text-xs" style={{ color: "var(--fg-tertiary)" }}>Ước tính API (USD)</span>
                <p className="text-sm font-semibold mt-0.5" style={{ color: "var(--fg-primary)" }}>
                  {formatCost(job.usage_stats?.total_cost_usd ?? job.usage_stats?.estimated_cost_usd ?? 0)}
                </p>
                <span className="text-[11px] text-emerald-600 dark:text-emerald-400 font-medium">
                  ~{estimateVndFromUsd(
                    job.usage_stats?.total_cost_usd ?? job.usage_stats?.estimated_cost_usd ?? 0,
                    job.usage_stats?.usd_to_vnd_rate,
                  ).toLocaleString("vi-VN")} ₫
                </span>
              </div>
              <div className="p-3 rounded-md" style={{ background: "var(--bg-secondary)" }}>
                <span className="text-xs" style={{ color: "var(--fg-tertiary)" }}>Thời gian &amp; Lượt gọi</span>
                <p className="text-sm font-semibold mt-0.5" style={{ color: "var(--fg-primary)" }}>
                  {(job.usage_stats?.total_elapsed_seconds || 0).toFixed(1)}s
                </p>
                <span className="text-[11px]" style={{ color: "var(--fg-tertiary)" }}>
                  {job.usage_stats?.total_calls || 0} API calls
                </span>
              </div>
            </div>

            {/* Token Breakdown details */}
            {job.usage_stats && (
              <div className="space-y-2.5 p-2.5 rounded text-xs" style={{ background: "var(--bg-secondary)" }}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span style={{ color: "var(--fg-secondary)" }}>
                    <strong>Input:</strong> {formatNumber(job.usage_stats.total_input_tokens)}
                  </span>
                  <span style={{ color: "var(--fg-secondary)" }}>
                    <strong>Thinking:</strong> <span className="font-mono text-purple-600 dark:text-purple-400">{formatNumber(job.usage_stats.total_thinking_tokens)}</span>
                  </span>
                  <span style={{ color: "var(--fg-secondary)" }}>
                    <strong>Output:</strong> {formatNumber(job.usage_stats.total_output_tokens)}
                  </span>
                  <span style={{ color: "var(--fg-primary)" }}>
                    <strong>Tổng Billed:</strong> {formatNumber(job.usage_stats.total_tokens)} tokens
                  </span>
                </div>
                <p style={{ color: job.usage_stats.pricing_unknown || job.usage_stats.historical_cost_unverified || !job.usage_stats.pricing_version ? "var(--color-notion-orange)" : "var(--fg-tertiary)" }}>
                  {job.usage_stats.pricing_unknown || job.usage_stats.historical_cost_unverified || !job.usage_stats.pricing_version
                    ? "Dữ liệu chi phí chưa đầy đủ hoặc chưa đối soát; số hiển thị chỉ để tham khảo."
                    : <>Sau giảm giá model, trước credits khuyến mãi hoặc thanh toán bằng thẻ. Không phải số tiền bị trừ khỏi thẻ.{" "}
                        Tỷ giá hiển thị: {(job.usage_stats.usd_to_vnd_rate ?? DEFAULT_USD_TO_VND_ESTIMATE_RATE).toLocaleString("vi-VN")} đ/USD (ước tính).</>}
                </p>
                {(!job.usage_stats.historical_cost_unverified && job.usage_stats.pricing_version && (job.usage_stats.gross_cost_usd != null || job.usage_stats.model_discount_usd != null)) && (
                  <p style={{ color: "var(--fg-tertiary)" }}>
                    Giá gốc {formatCost(job.usage_stats.gross_cost_usd ?? 0)} · giảm giá model {formatCost(job.usage_stats.model_discount_usd ?? 0)}.
                  </p>
                )}
              </div>
            )}

            {/* Technical Parameters details */}
            {job.technical_params && Object.keys(job.technical_params).length > 0 && (
              <div className="space-y-1.5 pt-2" style={{ borderTop: "1px solid var(--border-default)" }}>
                <span className="text-xs font-medium" style={{ color: "var(--fg-secondary)" }}>
                  Cấu hình kỹ thuật:
                </span>
                <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 text-xs">
                  {Object.entries(job.technical_params).map(([key, value]) => (
                    <div key={key} className="flex items-center justify-between p-1.5 rounded" style={{ background: "var(--bg-secondary)" }}>
                      <span className="capitalize" style={{ color: "var(--fg-tertiary)" }}>{key.replace(/_/g, " ")}:</span>
                      <span className="font-medium truncate max-w-[120px]" style={{ color: "var(--fg-primary)" }}>
                        {typeof value === "object" ? JSON.stringify(value) : String(value)}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </CardContent>
        </Card>
      )}

      {/* Download Outputs */}
      {outputs.length > 0 && (
        <Card>
          <CardHeader>
            <h3 className="text-[15px] font-semibold flex items-center gap-2">
              <Download className="w-4 h-4" style={{ color: "var(--fg-icon)" }} strokeWidth={1.5} />
              {t.jobs.downloadOutputs}
            </h3>
          </CardHeader>
          <CardContent>
            {job._outputPaths?.editorial && (
              <div className="mb-4 p-3 rounded-md" style={{ background: "var(--bg-secondary)", border: "1px solid var(--border-default)" }}>
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <p className="text-sm font-medium" style={{ color: "var(--fg-primary)" }}>
                      Nhập lại bản ChatGPT đã biên tập
                    </p>
                    <p className="text-xs mt-0.5" style={{ color: "var(--fg-secondary)" }}>
                      Tải lên gói ZIP đã sửa để tạo bản EPUB và Word mới. Giữ nguyên các tệp nguồn và bản nháp trong gói. Bản dịch gốc được giữ lại.
                    </p>
                  </div>
                  <input
                    ref={editorialImportInputRef}
                    className="hidden"
                    type="file"
                    accept=".zip,application/zip"
                    onChange={(event) => void importEditorialBundle(event.target.files?.[0])}
                  />
                  <Button
                    variant="secondary"
                    size="sm"
                    loading={editorialImporting}
                    disabled={editorialImporting}
                    onClick={() => editorialImportInputRef.current?.click()}
                  >
                    <Upload className="w-4 h-4 mr-1.5" strokeWidth={1.5} />
                    {editorialImporting ? "Đang kiểm tra và xuất bản…" : "Nhập ZIP đã biên tập"}
                  </Button>
                </div>
                {editorialImportError && (
                  <p className="mt-2 text-xs" style={{ color: "var(--color-notion-red)" }}>{editorialImportError}</p>
                )}
                {editorialImportWarnings.length > 0 && (
                  <div className="mt-2 text-xs space-y-1" style={{ color: "var(--color-notion-orange)" }}>
                    {editorialImportWarnings.map((warning) => <p key={warning}>⚠ {warning}</p>)}
                  </div>
                )}
              </div>
            )}
            {/* UX-22: PDF preview */}
            {outputs.some((o) => o.format === "pdf") && (
              <div className="mb-3">
                <iframe
                  src={`${API_BASE}/api/v2/jobs/${id}/download/pdf`}
                  style={{
                    width: "100%",
                    height: 400,
                    border: "1px solid var(--border-default)",
                    borderRadius: "var(--radius-md)",
                  }}
                  title="PDF Preview"
                />
              </div>
            )}
            <div className="space-y-2">
              {outputs.map((output) => (
                <DownloadButton
                  key={output.format}
                  jobId={id}
                  format={output.format}
                  filename={output.filename}
                />
              ))}
            </div>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
