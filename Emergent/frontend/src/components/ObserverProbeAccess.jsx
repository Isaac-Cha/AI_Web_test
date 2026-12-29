import { useCallback, useEffect, useRef, useState } from "react";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { OBSERVER_API } from "@/context/ObserverSession";

const control = "rounded-md border border-slate-600 bg-slate-900 px-3 py-2 text-sm hover:border-cyan-300 disabled:opacity-50";
const action = "rounded-md bg-cyan-300 px-4 py-2 text-sm font-semibold text-slate-950 disabled:opacity-50";
const timeLabel = (seconds) => seconds ? new Date(seconds * 1000).toLocaleString("zh-CN", { hour12: false }) : "暂无记录";
const states = { queued: "等待计算", running: "正在计算", failed: "计算失败", done: "计算完成" };
const message = (error) => typeof error.response?.data?.detail === "string" ? error.response.data.detail : error.message;

// Mount only for an open dialog. A late response can never populate another account's dialog.
export function ProbePairingDialog({ target, issue, close }) {
  const [pairing, setPairing] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);
  const requested = useRef(false);

  const generate = useCallback(async () => {
    setBusy(true);
    setError("");
    setPairing(null);
    setCopied(false);
    try { setPairing(await issue()); }
    catch (err) { setError(message(err)); }
    finally { setBusy(false); }
  }, [issue]);

  useEffect(() => {
    if (!requested.current) {
      requested.current = true;
      generate();
    }
  }, [generate]);

  useEffect(() => {
    if (!pairing) return;
    const timer = window.setTimeout(() => {
      setPairing(null);
      setError("首次绑定时间已过。如尚未同步，请重新生成绑定码。");
    }, (pairing.expires_in || 1200) * 1000);
    return () => window.clearTimeout(timer);
  }, [pairing]);

  async function copy() {
    try { await navigator.clipboard.writeText(pairing.code); setCopied(true); }
    catch { setError("复制失败，请选中绑定码手动复制。"); }
  }

  const origin = new URL(pairing?.endpoint || "https://www.cg-fintech.com").origin;
  return <Dialog open onOpenChange={(open) => { if (!open) close(); }}>
    <DialogContent className="max-h-[90dvh] max-w-2xl overflow-y-auto border-slate-700 bg-slate-900 text-slate-100">
      <DialogHeader>
        <DialogTitle>{target ? "绑定探针" : "添加观摩账号"}</DialogTitle>
        <DialogDescription className="break-words text-slate-300">
          {target ? "仅适用于 " + target : "在 MT4／MT5 中登录需要上传的账号。每个新账号首次上传都需要单独绑定。"}
        </DialogDescription>
      </DialogHeader>
      <div className="min-w-0 space-y-3 rounded-lg border border-cyan-300/20 bg-slate-950/60 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
          <span>绑定码 · 请在 20 分钟内首次使用</span>
          <button type="button" className={control} disabled={busy} onClick={generate}>
            {busy ? "正在生成…" : pairing ? "重新生成" : "生成绑定码"}
          </button>
        </div>
        {pairing && <>
          <div className="flex flex-wrap items-center gap-2">
            <input aria-label="探针绑定码" className={control + " min-w-0 flex-1 font-mono text-cyan-200"}
              value={pairing.code} readOnly autoComplete="off" onFocus={(e) => e.target.select()} />
            <button type="button" className={action} onClick={copy}>{copied ? "已复制" : "复制"}</button>
          </div>
          <p className="break-all text-sm text-slate-300">WebsiteUploadUrl　<code>{pairing.endpoint}</code></p>
        </>}
        {error && <p role="alert" className="text-sm text-red-300">{error}</p>}
      </div>
      <ol className="list-decimal space-y-2 pl-5 text-sm leading-relaxed text-slate-300">
        <li>将探针放入终端的 MQL4／MQL5 Experts 目录，登录对应交易账号，选择要同步的历史范围。</li>
        <li>允许 WebRequest 连接 <code className="break-all">{origin}</code>。挂载探针，按 F7 在 <code>WebsiteBindingCode</code> 填入绑定码。需要持续上传时，<code>HistoryTo</code> 保留默认值 0。</li>
        <li>看到「已同步到网站」即为上传成功。探针 1.13 起默认记住本机授权，同一 Windows 用户切回已绑定账号后会继续上传。共用电脑请关闭 <code>RememberDevice</code>，离开前移除探针，勿保存含绑定码的模板。</li>
      </ol>
      <div className="flex flex-wrap items-center gap-2">
        <a className={control} href={OBSERVER_API + "/probe/mt4"}>下载 MT4 探针</a>
        <a className={control} href={OBSERVER_API + "/probe/mt5"}>下载 MT5 探针</a>
        <button type="button" className={action + " ml-auto"} onClick={close}>关闭</button>
      </div>
    </DialogContent>
  </Dialog>;
}

export function ProbeAccess({ target, sync, calculation, admin = false, post, onRevoked, onRefresh }) {
  const [binding, setBinding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  async function revoke() {
    if (!window.confirm("确定撤销「" + target + "」的全部探针授权？所有设备都需要重新绑定，已上传的历史记录会保留。")) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await post("revoke");
      onRevoked();
      setNotice("已撤销该账号的全部探针授权。继续上传前请重新绑定。");
    } catch (err) { setError(message(err)); }
    finally { setBusy(false); }
  }

  return <section className="space-y-3 rounded-lg border border-slate-700 bg-slate-900 p-4 text-sm md:p-6">
    <div className="flex flex-wrap items-center gap-3">
      <h2 className="mr-auto text-lg font-semibold">探针管理</h2>
      {onRefresh && <button type="button" className={control} onClick={onRefresh}>刷新状态</button>}
      <button type="button" className={action} disabled={busy || !sync.ready} onClick={() => { setNotice(""); setError(""); setBinding(true); }}>
        {admin ? "绑定探针" : "重新绑定探针"}
      </button>
      <button type="button" className={control + " text-red-300"} disabled={busy || !sync.ready} onClick={revoke}>
        {busy ? "正在撤销…" : "撤销全部探针授权"}
      </button>
    </div>
    <dl className="flex flex-wrap gap-x-8 gap-y-2 tabular-nums">
      <div><dt className="text-slate-400">最近同步</dt><dd>{timeLabel(sync.last_sync)}</dd></div>
      <div><dt className="text-slate-400">设备授权</dt><dd>{sync.ready ? (sync.device_count ?? 0) + " 条有效" : "—"}</dd></div>
      {admin && <div><dt className="text-slate-400">最近更新公开版本</dt><dd>{timeLabel(sync.last_published)}</dd></div>}
      {admin && calculation?.state && <div><dt className="text-slate-400">统计状态</dt><dd>{states[calculation.state]}</dd></div>}
    </dl>
    <p className="leading-relaxed text-slate-300">
      探针 1.13 起，在同一 Windows 用户下切回已绑定账号即可续传。换电脑或清除授权后，请在这里重新绑定。
      {admin ? "统计完成后自动更新原公开版本，保留原链接和展示设置，无需重复添加账号。" : "已公开的策略需点击「更新公开版本」才会同步到公开页面。"}
    </p>
    {sync.warning && <p className="text-amber-300" role="status">{sync.warning}</p>}
    {error && <p className="text-red-300" role="alert">{error}</p>}
    {notice && <p className="text-cyan-200" role="status">{notice}</p>}
    {binding && sync.ready && <ProbePairingDialog target={target} issue={() => post("pairing")}
      close={() => { setBinding(false); onRefresh?.(); }} />}
  </section>;
}
