"use client";

import { useState } from "react";
import { useLocale } from "@/lib/i18n";
import { useSettingsSection, useUpdateSettings } from "@/lib/api/hooks";
import type { GeminiAccessConfig, GeminiAccessStatus, GeminiFreeProject } from "@/lib/api/types";
import { Card, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { FieldInput, FieldSelect } from "./form-fields";

export function GeminiAccessPanel() {
  const { locale } = useLocale();
  const vi = locale === "vi";
  const text = (a: string, b: string) => vi ? a : b;
  const query = useSettingsSection<GeminiAccessConfig>("gemini_access");
  const status = useSettingsSection<GeminiAccessStatus>("gemini-access/status");
  const update = useUpdateSettings<GeminiAccessConfig>("gemini_access");
  const [draft, setDraft] = useState<GeminiAccessConfig | null>(null);
  const [saved, setSaved] = useState(false);
  const form = draft || query.data;
  if (query.isError) return <p role="alert">{text("Không tải được cấu hình Gemini.", "Could not load Gemini settings.")}</p>;
  if (!form) return <div className="h-24 skeleton" />;
  const change = <K extends keyof GeminiAccessConfig>(key: K, value: GeminiAccessConfig[K]) => {
    setSaved(false);
    setDraft({ ...form, [key]: value });
  };
  const projectChange = (index: number, delta: Partial<GeminiFreeProject>) =>
    change("free_projects", form.free_projects.map((p, i) => i === index ? { ...p, ...delta } : p));
  const ceiling = form.free_projects.reduce((sum, p) => sum + p.rpd * (p.independent_model_quotas ? form.fallback_models.length : 1), 0);
  return <Card><CardContent className="space-y-4">
    <h3 className="font-medium">{text("Nguồn dịch Gemini", "Gemini access")}</h3>
    <p className="text-sm">{text("Áp dụng cho job Gemini mới. Job đang chạy giữ cấu hình lúc bắt đầu.", "Applies to new Gemini jobs. Running jobs keep their original configuration.")}</p>
    <FieldSelect label={text("Phương án", "Access mode")} value={form.mode}
      onChange={v => change("mode", v as GeminiAccessConfig["mode"])} options={[
        { value: "existing", label: text("Giữ cấu hình hiện tại", "Keep existing connection") },
        { value: "paid", label: "1 · Gemini API — Paid Tier" },
        { value: "free", label: "2 · AI Studio — Free Tier" },
        { value: "antigravity", label: "3 · Antigravity — Google AI Pro" },
      ]} />
    {form.mode === "paid" && <>
      <p className="text-sm">{text("Dùng API key của project đã bật Cloud Billing. Thuê bao Gemini Pro không tự cấp Tier 1; nhập hạn mức đang hiển thị trong AI Studio.", "Use a key from a Cloud Billing project. Gemini Pro does not automatically grant Tier 1; enter your active AI Studio limits.")}</p>
      <FieldInput label="Project ID" value={form.paid_project_id} onChange={v => change("paid_project_id", String(v))} />
      <FieldInput label="Paid API key" type="password" value={form.paid_api_key} onChange={v => change("paid_api_key", String(v))}
        hint={text("Để trống để dùng Google API key bên dưới. Kiểm tra project của key trước khi dịch.", "Leave blank to use the Google API key below. Verify the key's project before translating.")} />
      <div className="grid grid-cols-3 gap-3">{(["rpm", "tpm", "rpd"] as const).map(k => <FieldInput key={k} label={k.toUpperCase()} type="number" min={1}
        value={form[`paid_${k}`]} onChange={v => change(`paid_${k}`, Number(v))} />)}</div>
    </>}
    {form.mode === "free" && <>
      <p className="text-sm">{text("Tối đa 5 project độc lập. Nhiều key cùng project dùng chung quota. Các giới hạn dưới đây là ngân sách của app, không xác minh được quyền Free Tier của Google.", "Up to 5 independent projects. Keys in one project share quota. These are app budgets; they do not verify Google's Free Tier entitlement.")}</p>
      <p className="text-sm">{text("Thứ tự model được phép dự phòng:", "Approved fallback order:")} <strong>{form.fallback_models.join(" → ")}</strong></p>
      {form.free_projects.map((p, i) => <fieldset key={i} className="space-y-3 border p-3 rounded-md">
        <legend>{text("Project", "Project")} {i + 1}</legend>
        <FieldInput label="Project ID" value={p.project_id} onChange={v => projectChange(i, { project_id: String(v), api_key: p.api_key.includes("****") ? "" : p.api_key, free_tier_confirmed: false })} />
        <FieldInput label={text("Tên gợi nhớ", "Label")} value={p.label} onChange={v => projectChange(i, { label: String(v) })} />
        <FieldInput label="API key" type="password" value={p.api_key} onChange={v => projectChange(i, { api_key: String(v), free_tier_confirmed: false })} />
        <div className="grid grid-cols-3 gap-3">{(["rpm", "tpm", "rpd"] as const).map(k => <FieldInput key={k} label={k.toUpperCase()} type="number" min={1}
          value={p[k]} onChange={v => projectChange(i, { [k]: Number(v) })} />)}</div>
        <label className="flex gap-2 text-sm"><input type="checkbox" checked={p.free_tier_confirmed} onChange={e => projectChange(i, { free_tier_confirmed: e.target.checked })} />
          {text("Tôi đã kiểm tra project này đang ở Free Tier trong AI Studio.", "I verified this project is on Free Tier in AI Studio.")}</label>
        <label className="flex gap-2 text-sm"><input type="checkbox" checked={p.independent_model_quotas} onChange={e => projectChange(i, { independent_model_quotas: e.target.checked })} />
          {text("AI Studio hiển thị quota riêng cho từng model trên project này.", "AI Studio shows independent quotas for each model in this project.")}</label>
        <Button variant="ghost" size="sm" onClick={() => change("free_projects", form.free_projects.filter((_, n) => n !== i))}>{text("Bỏ project", "Remove project")}</Button>
      </fieldset>)}
      <Button variant="secondary" size="sm" disabled={form.free_projects.length >= 5} onClick={() => change("free_projects", [...form.free_projects,
        { project_id: "", label: "", api_key: "", rpm: 5, tpm: 250000, rpd: 20, independent_model_quotas: false, free_tier_confirmed: false }])}>{text("Thêm project", "Add project")}</Button>
      <p className="text-sm">{text(`Trần theo cấu hình: ${ceiling} lượt/ngày. Bao gồm mọi lần thử, phân tích và hiệu đính; không tương đương số đoạn dịch. Reset theo giờ Pacific.`, `Configured ceiling: ${ceiling} requests/day. Includes retries, analysis and editing, not just translated chunks. Resets at Pacific midnight.`)}</p>
      {status.data && <ul className="text-xs space-y-1">{status.data.free_usage.map(r => <li key={`${r.project_id}:${r.model}`}>{r.project_id} · {r.model}: {r.requests_today}/{r.rpd}</li>)}</ul>}
    </>}
    {form.mode === "antigravity" && <>
      <p className="text-sm">{text("Dùng agy đã đăng nhập trên máy chạy backend hoặc bridge. Gói Pro có quota 5 giờ và giới hạn tuần; app không biết trước số lượt còn lại. Tắt AI Credit Overages trong Antigravity nếu chỉ muốn dùng quota thuê bao.", "Uses authenticated agy on the backend or bridge host. Pro has five-hour and weekly limits; remaining calls are not known in advance. Disable AI Credit Overages in Antigravity to use only subscription quota.")}</p>
      <FieldInput label={text("Model ID từ agy models", "Model ID from agy models")} value={form.antigravity_model} onChange={v => change("antigravity_model", String(v))} />
      <FieldInput label={text("Bridge URL (để trống nếu backend chạy trên máy có agy)", "Bridge URL (blank for agy on the backend host)")} value={form.bridge_url}
        onChange={v => change("bridge_url", String(v))} placeholder="http://host.docker.internal:8318" />
      <FieldInput label="Bridge token" type="password" value={form.bridge_token} onChange={v => change("bridge_token", String(v))} />
      <p className="text-xs">{text("Docker: chạy scripts/antigravity_bridge.py trên máy Mac với BOOKDESK_AGY_BRIDGE_TOKEN, rồi nhập cùng token ở đây. Render cần backend/bridge có thể kết nối tới nhau; localhost trên Render không phải máy Mac.", "Docker: run scripts/antigravity_bridge.py on the Mac with BOOKDESK_AGY_BRIDGE_TOKEN, then enter the same token here. Render needs a reachable backend/bridge; its localhost is not your Mac.")}</p>
      <p className="text-xs">{status.data?.cli_available ? text("Đã tìm thấy CLI ở backend; chưa xác minh đăng nhập.", "CLI found on backend; authentication not verified.") : text("Chưa tìm thấy CLI ở backend. Dùng bridge nếu app chạy Docker.", "No CLI found on backend. Use a bridge when running in Docker.")}</p>
    </>}
    <p className="text-xs">{text("Hết quota: app chờ và tự thử lại; chế độ Free/Antigravity không tự chuyển sang API trả phí. Bộ đếm chỉ biết lượt gọi qua BookDesk. PDF cần có lớp văn bản; app không tự gọi OCR trả phí ở hai chế độ này.", "On quota exhaustion, BookDesk waits and retries. Free/Antigravity never automatically switch to paid APIs. Counters cover only BookDesk requests. PDFs need a text layer; these modes do not invoke paid OCR.")}</p>
    {update.isError && <p role="alert" className="text-sm text-red-500">{text("Không lưu được. Kiểm tra Project ID, key trùng và các giới hạn.", "Could not save. Check project IDs, duplicate keys and limits.")}</p>}
    {saved && <p role="status">{text("Đã lưu nguồn Gemini cho job mới.", "Gemini access saved for new jobs.")}</p>}
    <Button variant="primary" onClick={() => update.mutate(form, { onSuccess: data => { setDraft(data as GeminiAccessConfig); setSaved(true); void status.refetch(); } })} loading={update.isPending}>
      {text("Lưu nguồn Gemini", "Save Gemini access")}
    </Button>
  </CardContent></Card>;
}
