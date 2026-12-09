import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { LineChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { OBSERVER_API as base, observerRequest as api, ObserverUserControls, useObserverSession } from "@/context/ObserverSession";
const periods = { day: "日", week: "周", month: "月", quarter: "季", year: "年" };
const stateLabels = { queued: "等待计算", running: "正在处理", done: "已完成", failed: "处理失败" };
const kinds = { deposit: "入金", withdrawal: "出金", adjustment: "余额调整", credit: "信用金", bonus: "赠金", rebate: "返佣", unknown: "未归类" };
const fmt = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 });
const value = (n) => Number.isFinite(n) ? fmt.format(n) : "—";
const pct = (n) => Number.isFinite(n) ? value(n * 100) + "%" : "—";
const numberClass = (n) => n > 0 ? "text-red-400" : n < 0 ? "text-emerald-400" : "";
const panel = "rounded-lg border border-white/10 bg-slate-900/90 p-4 md:p-6";
const control = "rounded-md border border-slate-600 bg-slate-900 px-3 py-2 text-sm";
const action = "rounded-md bg-cyan-300 px-4 py-2 font-semibold text-slate-950 disabled:opacity-50";

function Table({ columns, children }) {
  return <div className="overflow-x-auto">
    <table className="w-full text-left text-sm whitespace-nowrap">
      <thead className="text-slate-300"><tr>{columns.map((col) => <th key={col} className="px-2 py-2">{col}</th>)}</tr></thead>
      <tbody className="[&_td]:px-2 [&_td]:py-2 [&_tr:nth-child(even)]:bg-white/5">{children}</tbody>
    </table>
  </div>;
}

function ProbeDownloads() {
  return <section className={panel + " space-y-3"}>
    <h2 className="text-lg font-semibold">探针下载</h2>
    <p className="text-sm text-slate-300">在终端点击「文件 → 打开数据文件夹」，将探针放入对应的 MQL/Experts 目录，再挂载到图表。</p>
    <div className="grid gap-3 sm:grid-cols-2">
      {[["MT4", "mt4", "MQL4/Experts", "EX4"], ["MT5", "mt5", "MQL5/Experts", "EX5"]].map(([name, route, directory, type]) =>
        <a className={control + " flex flex-col gap-1 hover:border-cyan-300"} key={name} href={base + "/probe/" + route}>
          <strong>下载 {name} 探针（{type}）</strong><span className="text-slate-300">安装目录 <code>{directory}</code></span>
        </a>)}
    </div>
  </section>;
}

function WorkbenchNotes() {
  return <section className={panel + " space-y-2"}>
    <h2 className="text-base font-semibold">备注</h2>
    <ol className="list-decimal space-y-1 pl-5 text-sm text-slate-300">
      <li>因不同平台数据不一致，部分计算数据不精准，仅做参考，有问题请联系开发者。</li>
      <li>若存在非授权账号信息，请联系开发者删除。</li>
    </ol>
  </section>;
}

function WorkbenchGuide() {
  return <section className={panel + " space-y-2"}>
    <h2 className="text-base font-semibold">使用说明</h2>
    <ol className="list-decimal space-y-2 pl-5 text-sm text-slate-300">
      <li>点击「添加观摩账号」，登录后获取探针绑定码。</li>
      <li>在 MT4／MT5 登录账号，并选择需要分析的交易历史时间段。MT4 可在账户历史中选择区间，MT5 可在探针参数中填写 <code>HistoryFrom</code> 和 <code>HistoryTo</code>，时间按券商服务器时间填写。</li>
      <li>下载对应探针，放入 <code>MQL4/Experts</code> 或 <code>MQL5/Experts</code>，挂载到图表并填入绑定码。</li>
      <li>点击「初次调取该账号历史交易数据」，等待自动上传成功。</li>
    </ol>
  </section>;
}

function Setup({ pairing, createPairing }) {
  const serverUrl = new URL(pairing?.endpoint || "https://www.cg-fintech.com/api/observer/ingest");
  return <section className={panel + " space-y-4"}>
    <div className="flex flex-wrap gap-3 items-center">
      <h2 className="text-lg font-semibold mr-auto">连接 MT4／MT5</h2>
      <a className={control} href={base + "/probe/mt4"}>下载 MT4 探针</a>
      <a className={control} href={base + "/probe/mt5"}>下载 MT5 探针</a>
      <button type="button" className={action} onClick={createPairing}>生成绑定码</button>
    </div>
    <ol className="list-decimal pl-5 space-y-2 text-sm text-slate-300">
      <li>将探针放入终端数据目录的 MQL4／MQL5 Experts 文件夹。登录模拟或实盘观摩账号并选择所需的账户历史范围。</li>
      <li>允许 WebRequest 连接 <code>{serverUrl.origin}</code>，挂载探针并填入绑定码。</li>
      <li>绑定后自动上传历史和增量数据。同步成功后，账号会出现在下方。</li>
    </ol>
    {pairing && <label className="block text-sm">20 分钟内首次使用
      <input className={control + " mt-1 block w-full max-w-sm font-mono"} value={pairing.code} readOnly onFocus={(e) => e.target.select()} />
      <span className="mt-2 block text-slate-300">WebsiteUploadUrl <code>{pairing.endpoint}</code></span>
    </label>}
  </section>;
}

function Performance({ data, period, setPeriod, assessment }) {
  const [pageSize, setPageSize] = useState(20);
  const [page, setPage] = useState(1);
  const rows = data.periods || [];
  const pageCount = Math.max(1, Math.ceil(rows.length / pageSize));
  const currentPage = Math.min(page, pageCount);
  const offset = (currentPage - 1) * pageSize;
  const s = data.summary;
  if (!s) return <p>暂无可统计记录。</p>;
  const drawdown = s.equity_dd?.percent;
  const maxLoss = s.all_batches?.batch?.value;
  return <div className="space-y-5">
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-7">
      {[["余额", value(s.balance)], ["初始资金", value(s.initial)], ["已实现净盈亏", value(s.profit), s.profit],
       ["胜率", pct(s.win_rate)], ["历史最大浮亏", Number.isFinite(maxLoss) ? value(-maxLoss) : "—", -maxLoss],
       ["采样净值回撤", pct(drawdown)], ["不到 3 分钟订单", pct(s.under_three_minutes_rate)]].map(([label, val, sign]) =>
        <div className={panel} key={label}><div className="text-xs text-slate-300">{label}</div>
          <div className={"mt-2 font-mono " + numberClass(sign)}>{val}</div></div>)}
    </div>
    {assessment}
    <section className={panel + " space-y-3"}>
      <h3 className="font-semibold">累计交易净盈亏</h3>
      {data.profit_curve?.length > 1 ? <ResponsiveContainer width="100%" height={220}>
        <LineChart data={data.profit_curve.map(([date, profit]) => ({ date: date.slice(0, 10), profit }))}>
          <XAxis dataKey="date" minTickGap={30} tick={{ fill: "#cbd5e1", fontSize: 12 }} />
          <YAxis tick={{ fill: "#cbd5e1", fontSize: 12 }} />
          <Tooltip contentStyle={{ background: "#0f172a", color: "#e2e8f0" }} formatter={(n) => [value(n), "净盈亏"]} />
          <Line dataKey="profit" stroke="#67e8f9" dot={false} strokeWidth={2} isAnimationActive={false} />
        </LineChart>
      </ResponsiveContainer> : <p className="text-sm text-slate-400">暂无平仓收益曲线</p>}
    </section>
    <section className={panel}>
      <div className="flex flex-wrap gap-2 mb-3">
        <h3 className="font-semibold mr-auto">资金与交易表现</h3>
        {Object.entries(periods).map(([key, text]) => <button type="button" key={key}
          className={control + (key === period ? " border-cyan-300 text-cyan-200" : "")}
          aria-pressed={key === period} onClick={() => { setPage(1); setPeriod(key); }}>{text}</button>)}
      </div>
      <div className="mb-3 flex flex-wrap items-center gap-3 text-sm text-slate-300" aria-label="资金与交易表现分页">
        <label className="flex items-center gap-2">每页行数
          <select className={control} value={pageSize} onChange={(event) => { setPageSize(Number(event.target.value)); setPage(1); }}>
            {[20, 50, 100].map((size) => <option value={size} key={size}>{size}</option>)}
          </select>
        </label>
        <span aria-live="polite">{rows.length ? (offset + 1) + "–" + Math.min(offset + pageSize, rows.length) : "0"} ／ 共 {rows.length} 行</span>
        <div className="flex items-center gap-2">
          <button className={control + " disabled:opacity-50"} disabled={currentPage <= 1} onClick={() => setPage(currentPage - 1)}>上一页</button>
          <span>{currentPage} ／ {pageCount} 页</span>
          <button className={control + " disabled:opacity-50"} disabled={currentPage >= pageCount} onClick={() => setPage(currentPage + 1)}>下一页</button>
        </div>
      </div>
      <Table columns={["日期", "笔数", "手数", "净盈亏", "收益率", "入金", "出金", "余额", "最大浮亏"]}>
        {rows.slice(offset, offset + pageSize).map((row) => <tr key={row.date}>
          <td>{row.date}</td><td>{value(row.count)}</td><td>{value(row.lots)}</td>
          <td className={numberClass(row.profit)}>{value(row.profit)}</td>
          <td className={numberClass(row.booked_return)}>{pct(row.booked_return)}</td>
          <td>{value(row.deposit)}</td><td>{value(row.withdrawal)}</td><td>{value(row.balance)}</td>
          <td className={numberClass(-row.daily_loss)} title={row.daily_loss_note || "暂无可用的历史浮亏数据"}>
            {Number.isFinite(row.daily_loss) ? value(-row.daily_loss) : "—"}</td>
        </tr>)}
      </Table>
    </section>
    <details className={panel}>
      <summary className="cursor-pointer">交易统计 · 已平仓 {value(s.count)} 笔{data.active_count != null && " · 持仓 " + value(data.active_count) + " 笔"}</summary>
      <dl className="mt-4 grid grid-cols-2 gap-3 text-sm md:grid-cols-4">
        {[["累计手数", s.lots], ["最小手数", s.lot_min], ["最大手数", s.lot_max], ["平均手数", s.mean_lot],
          ["利润因子", s.factor], ["盈亏比", s.payoff], ["平均持仓秒数", s.duration], ["交易天数", s.trade_days],
          ["最大单笔盈利", s.trade_gain], ["最大单笔亏损", s.trade_loss], ["最大连续亏损笔数", s.position_streak?.count],
          ["最大连续亏损金额", s.position_streak?.worst], ["余额对账差额", s.reconciliation]].map(([label, n]) => <div key={label}>
          <dt className="text-slate-400">{label}</dt><dd className="mt-1 font-mono">{value(n)}</dd>
        </div>)}
      </dl>
      {data.active?.length ? <Table columns={["品种", "方向", "手数", "开仓时间", "开仓价", "当前浮动盈亏"]}>
        {data.active.map((row) => <tr key={row.ticket}><td>{row.symbol}</td><td>{row.side === "buy" ? "多" : "空"}</td>
          <td>{value(row.lots)}</td><td>{row.opened}</td><td>{value(row.entry)}</td>
          <td className={numberClass(row.floating)}>{value(row.floating)}</td></tr>)}
      </Table> : null}
      {data.risk?.days?.some((row) => row.pending?.length) &&
        <p className="mt-3 text-sm text-slate-300">部分持仓时段缺少可用报价或估值条件，见每日最大浮亏栏。</p>}
    </details>
    <details className={panel}>
      <summary className="cursor-pointer">资金流水 · 入金 {value(s.deposit)}（{s.deposit_count} 笔） · 出金 {value(s.withdrawal)}（{s.withdrawal_count} 笔）</summary>
      {data.terminal_funding?.length ? <Table columns={["时间", "类型", "金额", "备注"]}>
        {data.terminal_funding.map((row) => <tr key={row.ticket}><td>{row.time}</td><td>{kinds[row.kind] || row.kind}</td>
          <td className={numberClass(row.amount)}>{value(row.amount)}</td><td>{row.comment || "—"}</td></tr>)}
      </Table> : data.terminal_funding ? <p className="mt-3 text-sm">暂无终端资金流水</p> : <p className="mt-3 text-sm text-slate-300">公开报表显示资金汇总。</p>}
    </details>
  </div>;
}

function Accounts({ entries, isPublic, open }) {
  const title = isPublic ? "公开观摩账号" : "我的观摩账号";
  return <section className={panel}>
    <h2 className="text-lg font-semibold mb-3">{title} <span className="text-sm font-normal text-slate-400">{entries.length} 个</span></h2>
    {entries.length ? <Table columns={["账号", "累计净盈亏", "日均", "周均", "月均", "年均", "总收益率", "收益曲线", "评分", ...(!isPublic ? ["状态"] : [])]}>
      {entries.map((a) => <tr key={a.id} onClick={() => open(a.id)} className="cursor-pointer hover:bg-slate-700/30">
        <td><button type="button" className="text-left text-cyan-200 hover:underline" onClick={(e) => { e.stopPropagation(); open(a.id); }}>
          {isPublic ? a.label : (a.label !== a.login ? a.label + " · " + a.login : a.login)}
        </button><div className="text-xs text-slate-400">{[a.platform, a.server, a.account_type].filter(Boolean).join(" · ")}</div></td>
        <td className={numberClass(a.statistics?.net_profit)}>{value(a.statistics?.net_profit)} {a.currency}</td>
        {["day_return", "week_return", "month_return", "annual_return", "total_return"].map((k) =>
          <td key={k} className={numberClass(a.statistics?.[k])}>{pct(a.statistics?.[k])}</td>)}
        <td>{a.profit_curve_thumbnail && <img width="112" height="36" alt="收益曲线" loading="lazy"
          src={"data:image/png;base64," + a.profit_curve_thumbnail} />}</td>
        <td>{value(a.score)}</td>
        {!isPublic && <td>{stateLabels[a.state] || "等待数据"}</td>}
      </tr>)}
    </Table> : <p className="text-sm text-slate-300">{isPublic ? "暂无公开分析。" : "绑定探针后会自动添加账号。"}</p>}
  </section>;
}

function Assessment({ result }) {
  return result && <div className="space-y-3">
    <p aria-label="策略评分" className="text-5xl font-bold tabular-nums text-cyan-200">{result.score ?? "证据不足"}</p>
    {result.scores && <p>盈利 {value(result.scores.profitability)}／45 · 风险 {value(result.scores.tail_risk)}／35 · 执行 {value(result.scores.execution)}／20</p>}
    {[["策略原理", "thesis"], ["优势", "strengths"], ["不足", "weaknesses"], ["结论", "conclusion"], ["数据覆盖", "coverage"]].map(([label, k]) =>
      result[k] && <div key={k}><h3 className="font-semibold">{label}</h3><p className="whitespace-pre-line text-slate-300">{result[k]}</p></div>)}
  </div>;
}

function Publication({ visibility, ready, saving, onChange }) {
  const [label, setLabel] = useState(visibility?.label || "");
  const isPublic = Boolean(visibility?.public);
  return <section className={panel + " space-y-3"}>
    <h3 className="font-semibold">策略公开设置</h3>
    <p className="text-sm text-slate-300">{isPublic ? "当前已公开统计和评估快照。" : "当前仅本人可见。"}</p>
    <form className="flex flex-wrap items-end gap-3" onSubmit={(event) => {
      event.preventDefault();
      onChange(true, label);
    }}>
      <label className="text-sm">公开名称<input className={control + " mt-1 block w-56 max-w-full"}
        maxLength={60} value={label} onChange={(event) => setLabel(event.target.value)} placeholder="例如：黄金趋势策略" /></label>
      <button className={action} disabled={!ready || saving}>{isPublic ? "更新公开版本" : "公开策略"}</button>
      {isPublic && <button type="button" className={control} disabled={saving} onClick={() => onChange(false, "")}>设为私有</button>}
    </form>
    {isPublic && visibility.id && <Link className="text-sm text-cyan-200 underline" to={"/observer?account=" + visibility.id}>查看公开页面</Link>}
  </section>;
}

export default function Observer() {
  const { user, requireLogin, clearSession } = useObserverSession();
  const [publicAccounts, setPublicAccounts] = useState(null);
  const [privateAccounts, setPrivateAccounts] = useState([]);
  const [privateAccount, select] = useState(null);
  const [searchParams, setSearchParams] = useSearchParams();
  const publicId = searchParams.get("account");
  const account = publicId || privateAccount;
  const [pairing, setPairing] = useState(null);
  const [setupOpen, setSetupOpen] = useState(false);
  const [setupError, setSetupError] = useState("");
  const [period, setPeriod] = useState("day");
  const [detail, setDetail] = useState(null);
  const [review, setReview] = useState(null);
  const [busy, setBusy] = useState(false);
  const [savingVisibility, setSavingVisibility] = useState(false);
  const [error, setError] = useState("");

  const owner = user?.id;
  const isPublic = Boolean(publicId);

  useEffect(() => {
    let active = true;
    api("/public/accounts").then((list) => { if (active) setPublicAccounts(list); }).catch((err) => {
      if (active) { setPublicAccounts([]); setError(err.message); }
    });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (owner) return;
    setPrivateAccounts([]);
    setPairing(null);
    setSetupOpen(false);
    if (account && !isPublic) select(null);
  }, [owner, account, isPublic]);

  useEffect(() => {
    if (!isPublic && !owner) return undefined;
    let active = true;
    let timer;
    async function refresh() {
      try {
        if (account && isPublic) {
          const result = await api("/public/accounts/" + account + "/report?period=" + period);
          if (active) setDetail(result);
        } else if (account) {
          const [result, assessment] = await Promise.all([
            api("/accounts/" + account + "/report?period=" + period),
            api("/accounts/" + account + "/evaluation")
          ]);
          if (active) { setDetail(result); setReview(assessment); }
        } else {
          const list = await api("/accounts");
          if (active) setPrivateAccounts(list);
        }
      } catch (err) {
        if (active && err.status === 401) clearSession();
        else if (active) setError(err.message);
      }
      if (active && !isPublic) timer = window.setTimeout(refresh, 5000);
    }
    refresh();
    return () => { active = false; window.clearTimeout(timer); };
  }, [owner, account, period, isPublic, clearSession]);

  async function createPairing() {
    setSetupError("");
    setPairing(null);
    try { setPairing(await api("/pairing", "POST")); }
    catch (err) { setSetupError(err.message); }
  }

  function addAccount() {
    requireLogin(() => {
      setSetupOpen(true);
      createPairing();
    });
  }

  async function generateReview() {
    setError("");
    setBusy(true);
    try { setReview(await api("/accounts/" + account + "/evaluation", "POST")); }
    catch (err) { setError(err.message); }
    finally { setBusy(false); }
  }

  async function setVisibility(publicly, label) {
    setError("");
    setSavingVisibility(true);
    try {
      const visibility = await api("/accounts/" + account + "/visibility", "PUT", { public: publicly, label });
      setDetail((prev) => prev?.report?.account?.id === account ? { ...prev, visibility } : prev);
      setPublicAccounts(await api("/public/accounts"));
    } catch (err) { setError(err.message); }
    finally { setSavingVisibility(false); }
  }

  function open(id) {
    setDetail(null);
    setReview(null);
    setError("");
    setPeriod("day");
    if (typeof id === "string") {
      select(null);
      setSearchParams({ account: id });
    } else {
      if (publicId) setSearchParams({});
      select(id);
    }
  }

  const s = detail?.report?.account?.id === account ? detail.report : null;
  const calcState = detail?.calculation?.state;
  const evalBusy = review?.state === "queued" || review?.state === "running";
  return <main className="min-h-screen bg-slate-950 text-slate-100 pb-24">
    <header className="sticky top-0 z-30 border-b border-white/10 bg-slate-950/95">
      <div className="mx-auto max-w-7xl flex justify-between items-center gap-3 px-4 md:px-8 py-3">
        <Link to="/" className="text-sm text-cyan-200">返回无限量化</Link>
        <ObserverUserControls />
      </div>
    </header>
    <div className="mx-auto max-w-7xl px-4 md:px-8 pt-6 space-y-5">
      <div className="flex flex-wrap justify-between items-center gap-3">
        <h1 className="text-3xl font-semibold tracking-tight">观摩账号分析</h1>
        <button type="button" className={action} onClick={addAccount}>添加观摩账号</button>
      </div>
      {error && <p role="alert" className="rounded border border-red-400/40 bg-red-950/30 p-3 text-red-200">{error}</p>}
      {!account && <>
        <ProbeDownloads />
        {publicAccounts ? <Accounts entries={publicAccounts} isPublic open={open} /> : <p role="status">正在读取公开账号…</p>}
        {owner && <Accounts entries={privateAccounts} open={open} />}
        <WorkbenchNotes />
        <WorkbenchGuide />
      </>}
      {account && <>
        <div className="flex flex-wrap items-center gap-3">
          <button className={control} onClick={() => open(null)}>返回账号列表</button>
          {s && <strong>{[isPublic ? s.account.label : s.account.login, s.account.server, s.account.currency].filter(Boolean).join(" · ")}</strong>}
          <span role="status" className="text-sm text-slate-300">{isPublic && s ? "公开分析 · 只读" : stateLabels[calcState] || "读取统计中"}</span>
        </div>
        {s && <Performance key={account} data={s} period={period} setPeriod={setPeriod} assessment={<section className={panel + " space-y-3"}>
          <div className="flex flex-wrap justify-between gap-2">
            <h2 className="text-lg font-semibold">策略评估</h2>
            {!isPublic && <button className={action} disabled={busy || evalBusy || calcState !== "done" || !s?.summary?.count}
              onClick={generateReview}>生成评估</button>}
          </div>
          {!isPublic && <p className="text-sm text-slate-300" role="status">
            {review?.state === "failed" ? "评估未完成，可重新生成。" : evalBusy ? "正在生成评估…" :
              review?.stale ? "此评估基于上一版统计。" : review?.result ? "" : "点击后使用匿名化统计证据生成 GPT 评估。"}
          </p>}
          <Assessment result={isPublic ? detail?.review : review?.result} />
        </section>} />}
        {!isPublic && s && <Publication key={account} visibility={detail?.visibility} ready={calcState === "done"}
          saving={savingVisibility} onChange={setVisibility} />}
      </>}
    </div>
    <Dialog open={setupOpen} onOpenChange={setSetupOpen}>
      <DialogContent className="max-h-[90dvh] max-w-2xl overflow-y-auto border-slate-700 bg-slate-900 text-slate-100">
        <DialogHeader><DialogTitle>添加观摩账号</DialogTitle>
          <DialogDescription className="sr-only">安装探针并绑定 MT4 或 MT5 账号</DialogDescription>
        </DialogHeader>
        {setupError && <p role="alert" className="text-red-300">{setupError}</p>}
        <Setup pairing={pairing} createPairing={createPairing} />
      </DialogContent>
    </Dialog>
  </main>;
}
