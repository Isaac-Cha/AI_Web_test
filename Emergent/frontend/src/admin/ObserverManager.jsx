import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { Accounts, Assessment, Performance, Uploader } from "@/pages/Observer";
import { ProbeAccess } from "@/components/ObserverProbeAccess";
import api from "./api";

const prefix = "/observer/admin";
const sameOrigin = { baseURL: "/api" };
const panel = "rounded-lg border border-slate-700 bg-slate-900 p-4 md:p-6";
const control = "rounded-md border border-slate-600 px-3 py-2 text-sm text-slate-100 hover:border-cyan-300";
const action = "rounded-md bg-cyan-300 px-4 py-2 text-sm font-semibold text-slate-950 disabled:opacity-50";
const errorText = (error) => typeof error.response?.data?.detail === "string" ? error.response.data.detail
  : "操作未完成，请检查观摩服务后重试。";

function useObserverAdmin(path) {
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const request = new AbortController();
    setError("");
    api.get(prefix + path, { ...sameOrigin, signal: request.signal }).then(({ data }) => setResult(data)).catch((error) => {
      if (!request.signal.aborted) setError(errorText(error));
    });
    return () => request.abort();
  }, [path, revision]);
  return { result, error, setResult, refresh: () => setRevision((current) => current + 1) };
}

function Message({ text, error = false }) {
  return text && <p role={error ? "alert" : "status"} className={error ? "text-sm text-red-300" : "text-sm text-cyan-200"}>{text}</p>;
}

export function ObserverAdminList() {
  const { result, error } = useObserverAdmin("/accounts");
  const navigate = useNavigate();
  return <div className="space-y-4">
    <div className="flex justify-end"><Link className={control} to="/admin/observer/probes">探针版本管理</Link></div>
    <Message text={error} error />
    {result ? <Accounts entries={result} admin open={(id) => navigate("/admin/observer/" + encodeURIComponent(id))} />
      : !error && <p role="status">正在读取观摩账号…</p>}
  </div>;
}

function AccountSettings({ detail, onSaved }) {
  const [form, setForm] = useState(detail.management);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const curated = detail.kind === "curated";

  const status = detail.management.archived ? "已归档" : !detail.owner_published ? "用户未公开"
    : detail.management.visible ? "公开展示" : "已下架";

  async function save(event) {
    event.preventDefault();
    setBusy(true);
    setMessage("");
    setError("");
    try {
      await api.put(prefix + "/accounts/" + encodeURIComponent(detail.id), form, sameOrigin);
      onSaved(form);
      setMessage("已保存账号管理设置");
    } catch (error) { setError(errorText(error)); }
    finally { setBusy(false); }
  }

  return <section className={panel + " space-y-3"}>
    <h2 className="text-lg font-semibold">账号管理 <span className="text-sm font-normal text-slate-400">{status}</span></h2>
    <form className="space-y-3" onSubmit={save}>
      <label className="block text-sm">{curated ? "公开名称" : "后台备注名称"}
        <input maxLength={60} value={form.label} placeholder={detail.account.label}
          onChange={(event) => setForm({ ...form, label: event.target.value })}
          className={control + " mt-1 block w-full max-w-sm"} />
      </label>
      <div className="flex flex-wrap gap-4 text-sm">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={form.visible} onChange={(event) => setForm({ ...form, visible: event.target.checked })} />
          {curated ? "在观摩列表展示" : "允许展示用户已公开的内容"}
        </label>
        {curated && <label className="flex items-center gap-2">
          <input type="checkbox" checked={form.featured} onChange={(event) => setForm({ ...form, featured: event.target.checked })} />
          在 EA 策略矩阵展示
        </label>}
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={form.archived} onChange={(event) => setForm({ ...form, archived: event.target.checked })} />
          归档并移出公开列表
        </label>
      </div>
      <button className={action} disabled={busy}>{busy ? "保存中…" : "保存设置"}</button>
    </form>
    <Message text={message} /><Message text={error} error />
  </section>;
}

export function ObserverAdminDetail() {
  const { account } = useParams();
  return <AccountDetail key={account} account={account} />;
}

function AccountDetail({ account }) {
  const [period, setPeriod] = useState("day");
  const path = "/accounts/" + encodeURIComponent(account);
  const { result, error, setResult, refresh } = useObserverAdmin(path + "/report?period=" + period);
  const detail = result?.id === account ? result : null;
  return <div className="space-y-5">
    <Link className={control + " inline-flex"} to="/admin/observer">返回观摩列表</Link>
    <Message text={error} error />
    {detail ? <>
      <div>
        <h1 className="text-2xl font-semibold">{detail.management.label || detail.account.label}</h1>
        <p className="mt-1 text-sm text-slate-400">
          {[detail.account.login, detail.account.platform, detail.account.server, detail.account.account_type, detail.account.currency].filter(Boolean).join(" · ")}
        </p>
      </div>
      <Uploader uploader={detail.uploader} />
      {detail.kind === "curated" && detail.sync && <ProbeAccess admin
        target={[detail.management.label || detail.account.label, detail.account.login, detail.account.platform, detail.account.server].filter(Boolean).join(" · ")}
        sync={detail.sync} calculation={detail.calculation} onRefresh={refresh} onRevoked={refresh}
        post={(operation) => api.post(prefix + path + "/" + operation, null, sameOrigin).then(({ data }) => data)} />}
      <AccountSettings detail={detail} onSaved={(management) => setResult((current) => ({ ...current, management }))} />
      {detail.report ? <Performance data={detail.report} period={period} setPeriod={setPeriod}
        assessment={detail.review && <section className={panel + " space-y-3"}>
          <h2 className="text-lg font-semibold">策略评估</h2><Assessment result={detail.review} />
        </section>} /> : <p role="status">暂无可统计记录</p>}
    </> : !error && <p role="status">正在读取账号详情…</p>}
  </div>;
}

function ProbeRelease({ platform, release, onUploaded }) {
  const [version, setVersion] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const extension = platform === "mt4" ? ".ex4" : ".ex5";

  async function upload(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const file = new FormData(form).get("probe");
    if (!file?.size || !file.name.toLowerCase().endsWith(extension)) {
      setError("请选择 " + extension + " 编译包");
      return;
    }
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const { data } = await api.post(prefix + "/probes/" + platform, file,
        { ...sameOrigin, params: { version }, headers: { "Content-Type": "application/octet-stream" } });
      onUploaded(data);
      form.reset();
      setVersion("");
      setMessage("已发布 v" + data.version);
    } catch (error) { setError(errorText(error)); }
    finally { setBusy(false); }
  }

  return <section className={panel + " space-y-3"}>
    <h2 className="text-lg font-semibold">{platform.toUpperCase()} 探针</h2>
    <p className="text-sm text-slate-300">当前版本 {release.available ? "v" + release.version : "暂无可下载版本"} · {release.source}</p>
    <form className="space-y-3" onSubmit={upload}>
      <label className="block text-sm">编译时的版本号
        <input required value={version} inputMode="decimal" placeholder="例如 1.11"
          className={control + " mt-1 block w-full max-w-48"} onChange={(event) => setVersion(event.target.value)} />
      </label>
      <label className="block text-sm">探针编译包
        <input required type="file" name="probe" accept={extension} className="mt-1 block w-full text-sm" />
      </label>
      <button className={action} disabled={busy}>{busy ? "上传中…" : "上传并发布新版"}</button>
    </form>
    {release.history?.length > 0 && <details className="text-sm text-slate-300">
      <summary className="cursor-pointer">上传记录</summary>
      <ul className="mt-2 space-y-1">{release.history.map((entry) => <li key={entry.version}>
        v{entry.version} · {new Date(entry.uploaded_at * 1000).toLocaleString("zh-CN")}
      </li>)}</ul>
    </details>}
    <Message text={message} /><Message text={error} error />
  </section>;
}

export function ObserverProbeAdmin() {
  const { result, error, setResult } = useObserverAdmin("/probes");
  function onUploaded(platform, release) {
    setResult((current) => ({ ...current, [platform]: { ...release, history: [release,
      ...current[platform].history.filter((entry) => entry.version !== release.version)].slice(0, 10) } }));
  }
  return <div className="space-y-4">
    <Link className={control + " inline-flex"} to="/admin/observer">返回观摩列表</Link>
    <h1 className="text-2xl font-semibold">探针版本管理</h1>
    <Message text={error} error />
    {result ? <div className="grid gap-4 lg:grid-cols-2">
      {["mt4", "mt5"].map((platform) => <ProbeRelease key={platform} platform={platform} release={result[platform]}
        onUploaded={(release) => onUploaded(platform, release)} />)}
    </div> : !error && <p role="status">正在读取探针版本…</p>}
  </div>;
}
