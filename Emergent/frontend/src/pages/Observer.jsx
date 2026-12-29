import { Fragment, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import ObserverGuide from "@/components/ObserverGuide";
import { LineChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { OBSERVER_API as base, observerRequest as api, ObserverUserControls, useObserverSession } from "@/context/ObserverSession";
import "./ObserverAccounts.css";
const periods = { day: "日", week: "周", month: "月", quarter: "季", year: "年" };
const stateLabels = { queued: "等待计算", running: "正在处理", done: "已完成", failed: "处理失败" };
const kinds = { deposit: "入金", withdrawal: "出金", adjustment: "余额调整", credit: "信用金", bonus: "赠金", rebate: "返佣", unknown: "未归类" };
const fmt = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 });
const quoteFmt = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 10, useGrouping: false });
const value = (n) => Number.isFinite(n) ? fmt.format(n) : "—";
const pct = (n) => Number.isFinite(n) ? value(n * 100) + "%" : "—";
const numberClass = (n) => n > 0 ? "text-red-400" : n < 0 ? "text-emerald-400" : "";
const panel = "rounded-lg border border-white/10 bg-slate-900/90 p-4 md:p-6";
const control = "rounded-md border border-slate-600 bg-slate-900 px-3 py-2 text-sm";
const action = "rounded-md bg-cyan-300 px-4 py-2 font-semibold text-slate-950 disabled:opacity-50";
const contactLabels = { email: "邮箱", wechat: "微信", qq: "QQ", phone: "手机号" };

function Table({ columns, children, accountList = false }) {
  return <div className={accountList ? "observer-account-list" : "overflow-x-auto"}>
    <table role="table" className={"w-full text-left text-sm " + (accountList ? "observer-account-table" : "whitespace-nowrap")}>
      <thead role="rowgroup" className="text-slate-300"><tr role="row">
        {columns.map((col) => <th scope="col" key={col} className="px-2 py-2">{col}</th>)}
      </tr></thead>
      <tbody role="rowgroup" className={accountList ? "" : "[&_td]:px-2 [&_td]:py-2 [&_tr:nth-child(even)]:bg-white/5"}>{children}</tbody>
    </table>
  </div>;
}

function ProbeDownloads() {
  const [versions, setVersions] = useState(null);
  const [checking, setChecking] = useState(false);
  const [versionMessage, setVersionMessage] = useState("");
  useEffect(() => {
    let live = true;
    api("/probe/versions").then((result) => { if (live) setVersions(result); }).catch(() => {});
    return () => { live = false; };
  }, []);
  async function checkVersion() {
    setChecking(true);
    setVersionMessage("");
    try {
      setVersions(await api("/probe/versions"));
      setVersionMessage("已刷新当前下载版本");
    } catch (error) { setVersionMessage(error.message); }
    finally { setChecking(false); }
  }
  return <section className={panel + " space-y-3"}>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-lg font-semibold">探针下载</h2>
      <button type="button" className={control} disabled={checking} onClick={checkVersion}>
        {checking ? "正在检查…" : "检查探针更新"}
      </button>
    </div>
    <p className="text-sm text-slate-300">在终端点击「文件 → 打开数据文件夹」，将探针放入对应的 MQL/Experts 目录，再挂载到图表。</p>
    <div className="grid gap-3 sm:grid-cols-2">
      {[["MT4", "mt4", "MQL4/Experts", "EX4"], ["MT5", "mt5", "MQL5/Experts", "EX5"]].map(([name, route, directory, type]) =>
        <a className={control + " flex flex-col gap-1 hover:border-cyan-300"} key={name} href={base + "/probe/" + route}>
          <strong>下载 {name} 探针（{type}）{versions?.[route]?.available && " · v" + versions[route].version}</strong>
          <span className="text-slate-300">安装目录 <code>{directory}</code></span>
        </a>)}
    </div>
    <p className="text-sm text-slate-300">更新时先从图表移除旧探针，覆盖 Experts 目录中的探针文件，再刷新导航器并重新挂载。</p>
    {versionMessage && <p role="status" className="text-sm text-slate-300">{versionMessage}</p>}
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

const lossAmount = (n) => Number.isFinite(n) ? -Math.abs(n) : null;
const quoteValue = (n) => Number.isFinite(n) ? quoteFmt.format(n) : "—";
const duration = (n) => !Number.isFinite(n) ? "—" : n < 60 ? `${value(n)} 秒` :
  `${Math.floor(n / 3600)} 小时 ${Math.floor(n % 3600 / 60)} 分`;

function StatisticsValue({ n, format = value }) {
  return <span className={numberClass(n)}>{format(n === 0 ? 0 : n)}</span>;
}

function TradingStatistics({ data }) {
  const s = data.summary;
  const account = data.account || {};
  const averages = [s.averages?.day, s.averages?.week, s.averages?.month];
  const groups = [
    ["账号与资金", [
      ["币种", account.currency || "—"],
      ["杠杆", Number.isFinite(account.leverage) && account.leverage > 0 ? `1:${value(account.leverage)}` : "—"],
      ["账号类型", account.account_type || "未核实"], ["已结算统计日", s.trade_days],
      ["初始资金", s.initial, value, s.initial_source || "需要已识别入金或终端余额"],
      ["首笔可见入金", s.first_deposit], ["最新余额", s.balance], ["最新终端净值", s.equity],
      ["累计已实现盈利率", s.booked_return, pct, s.booked_return_method || "需要有效资金基数"],
      ["总入金／次数", [s.deposit, s.deposit_count]], ["总出金／次数", [lossAmount(s.withdrawal), s.withdrawal_count]],
      ["首单后入金", s.after_open?.deposit], ["首单后出金", lossAmount(s.after_open?.withdrawal)],
      ["用途未识别流水／净额", [s.unresolved, s.unresolved_amount]], ["余额对账差额", s.reconciliation],
    ]],
    ["盈亏与风险", [
      ["已实现净盈亏", s.profit], ["盈利合计", s.gain], ["亏损合计", lossAmount(s.loss)],
      ["利润因子", s.factor], ["平均盈亏比", s.payoff], ["胜率", s.win_rate, pct],
      ["每手平均净损益", s.per_lot], ["单笔最大盈利", s.trade_gain], ["单笔最大亏损", s.trade_loss],
      ["平均盈利", s.mean_gain], ["平均亏损", s.mean_loss],
      ["完整持仓最长连亏", s.position_streak?.count], ["最长连亏段金额", lossAmount(s.position_streak?.amount)],
      ["完整持仓最大连亏额", lossAmount(s.position_streak?.worst)], ["批次最大连亏额", lossAmount(s.batch_streak?.worst)],
      ["历史最大浮亏", lossAmount(s.all_batches?.batch?.value), value, "需要持仓期间的报价与估值参数"],
      ["采样最低净值", s.min_equity], ["采样最大浮盈", s.max_floating],
      ["最高占用保证金", s.max_margin], ["最大使用仓位", s.max_used, pct],
      ["最低预付款比例", s.min_margin, pct, s.margin_level_source || "需要预付款比例或保证金快照"],
      ["期末余额回撤率", s.balance_dd?.percent, pct], ["持仓浮盈亏快照", s.current_float],
      ["净值采样回撤率", s.equity_dd?.percent, pct, s.equity_dd?.source || "需要有效的净值快照和资金流水"],
      ["净值采样回撤金额", lossAmount(s.equity_dd?.amount)],
    ]],
    ["交易与手数", [
      ["平仓交易条数", s.count], ["完整持仓数", s.complete_positions],
      ["盈利／亏损条数", [s.wins, s.losses]], ["交易频率（条／交易日）", s.frequency],
      ["多／空条数", [s.buy, s.sell]], ["交易品种数", s.symbols], ["总手数", s.lots],
      ["最小／最大手数", [s.lot_min, s.lot_max]], ["平均成交手数", s.mean_lot],
      ["平均持有时长", s.duration, duration],
      ["小于 3 分钟订单占比", s.under_three_minutes_rate, pct, Number.isFinite(s.timed_closed_count) &&
        `小于 3 分钟的平仓单／有效平仓单 ${value(s.under_three_minutes_count)}／${value(s.timed_closed_count)}`],
      ["日／周／月均手数", averages.map((item) => item?.lots)], ["日／周／月均净损益", averages.map((item) => item?.profit)],
      ["手动交易／损益", [s.origins?.manual?.count, s.origins?.manual?.profit]],
      ["EA 交易／损益", [s.origins?.expert?.count, s.origins?.expert?.profit]],
      ["交易来源未核实", s.origins?.unknown?.count], ["独立扣费", s.separate_fees],
    ]],
  ];
  return <div className="mt-4 space-y-5">
    {groups.map(([title, metrics]) => <section key={title}>
      <h4 className="mb-2 font-semibold">{title}</h4>
      <dl className="grid gap-2 text-sm sm:grid-cols-2 lg:grid-cols-4">
        {metrics.map(([label, metric, format, hint]) => {
          const values = Array.isArray(metric) ? metric : [metric];
          const missing = values.every((item) => item == null || item === "—");
          return <div key={label} className="rounded-md bg-white/5 p-3" title={hint || (missing ? "当前统计没有可用数据" : undefined)}>
            <dt className="text-slate-400">{label}</dt>
            <dd className="mt-1 font-mono">{values.map((entry, index) => <Fragment key={index}>
              {index > 0 && " / "}{typeof entry === "string" ? entry : <StatisticsValue n={entry} format={format} />}
            </Fragment>)}</dd>
          </div>;
        })}
      </dl>
    </section>)}
    <section>
      <h4 className="mb-2 font-semibold">最新点差</h4>
      {s.spreads?.length ? <Table columns={["品种", "点差（点）", "Bid", "Ask", "记录时间"]}>
        {s.spreads.map((quote) => <tr key={quote.symbol}>
          <td>{quote.symbol}</td><td><StatisticsValue n={quote.points} format={quoteValue} /></td>
          <td>{quoteValue(quote.bid)}</td><td>{quoteValue(quote.ask)}</td>
          <td>{quote.time || quote.recorded || "—"}{quote.time ? "（服务器时间）" : quote.recorded ? "（手动录入）" : ""}</td>
        </tr>)}
      </Table> : <p className="text-sm text-slate-400" title="缺少终端点差快照或手工点差记录">—</p>}
    </section>
  </div>;
}

export function Performance({ data, period, setPeriod, assessment }) {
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
            {Number.isFinite(row.daily_loss) ? <>
              {value(-row.daily_loss)}
              {row.daily_loss_precision && <small className="block text-xs text-slate-400">
                {row.daily_loss_precision === "m1" ? "M1 估算" : "Tick 估值"}{row.daily_loss_partial ? " · 部分覆盖" : ""}
              </small>}
            </> : "—"}</td>
        </tr>)}
      </Table>
    </section>
    <details className={panel}>
      <summary className="cursor-pointer">交易统计 · 已平仓 {value(s.count)} 笔{data.active_count != null && " · 持仓 " + value(data.active_count) + " 笔"}</summary>
      <TradingStatistics data={data} />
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

const accountRates = [
  ["day_return", "日均收益率"], ["week_return", "周均收益率"], ["month_return", "月均收益率"],
  ["annual_return", "年均收益率"], ["total_return", "总盈利率"],
];
const accountSort = [["", "账号名称"], ["trade_days", "已交易天数"], ...accountRates, ["score", "评分"]];
const defaultAccountFilters = { search: "", kind: "", publication: "", style: "", type: "", strategy: "", loss: "", drawdown: "", sort: "", direction: "desc" };
const strategyTypes = ["马丁", "网格", "对冲", "震荡", "趋势／顺势", "突破", "短线", "波段", "未核实"];

function accountPublication(account) {
  if (account.management?.archived) return "已归档";
  if (!account.owner_published) return "用户未公开";
  return account.management?.visible ? "公开展示" : "已下架";
}

export function Accounts({ entries, isPublic, open, admin = false }) {
  const [filters, setFilters] = useState(defaultAccountFilters);
  const title = admin ? "全部观摩账号" : isPublic ? "公开观摩账号" : "我的观摩账号";
  const field = (key) => ({
    value: filters[key],
    onChange: (event) => setFilters((current) => ({ ...current, [key]: event.target.value })),
  });
  const search = filters.search.trim().toLowerCase();
  const accounts = entries.filter((account) => {
    const tags = account.strategy_types || [];
    const stats = account.statistics || {};
    return [account.label, account.login, account.platform, account.server, account.uploader?.nickname, ...tags]
      .some((item) => String(item || "").toLowerCase().includes(search)) &&
      (!filters.kind || account.kind === filters.kind) &&
      (!filters.publication || accountPublication(account) === filters.publication) &&
      (!filters.style || (account.style || "未核实") === filters.style) &&
      (!filters.type || (account.account_type || "未核实") === filters.type) &&
      (!filters.strategy || (filters.strategy === "未核实" ? tags.length === 0 : tags.includes(filters.strategy))) &&
      (filters.loss === "" || (stats.max_loss != null && stats.max_loss <= Number(filters.loss))) &&
      (filters.drawdown === "" || (stats.max_drawdown != null && stats.max_drawdown * 100 <= Number(filters.drawdown)));
  }).sort((left, right) => {
    const byName = left.label.localeCompare(right.label, "zh-CN");
    if (!filters.sort) return byName;
    const a = filters.sort === "score" ? left.score : left.statistics?.[filters.sort];
    const b = filters.sort === "score" ? right.score : right.statistics?.[filters.sort];
    if (a == null || b == null) return a == null && b == null ? byName : a == null ? 1 : -1;
    return (filters.direction === "asc" ? a - b : b - a) || byName;
  });
  const columns = ["交易账号", "交易方式／策略", "收益曲线", "余额", "已实现净损益", "已交易天数",
    ...accountRates.map(([, label]) => label), "最大浮亏", "最大净值回撤率", "评分",
    ...(admin ? ["来源／上传者", "公开状态", "操作"] : !isPublic ? ["状态"] : [])];

  return <section className={panel + " space-y-3"}>
    <div className="flex flex-wrap items-end justify-between gap-3">
      <h2 className="text-lg font-semibold">{title} <span className="text-sm font-normal text-slate-400">{accounts.length} / {entries.length} 个账号</span></h2>
      <label className="flex min-w-0 max-w-full items-center gap-2 text-sm">
        <span className="shrink-0">查找账号</span>
        <input type="search" className={control + " min-w-0"} placeholder={admin ? "名称、账号或上传者" : "名称、账号、平台或服务器"} {...field("search")} />
      </label>
    </div>
    <div className="flex flex-wrap items-end gap-3 text-sm">
      {admin && <>
        <label>账号来源<select className={control + " mt-1 block w-full"} {...field("kind")}>
          <option value="">全部</option><option value="curated">我的策略</option><option value="customer">用户上传</option>
        </select></label>
        <label>公开状态<select className={control + " mt-1 block w-full"} {...field("publication")}>
          <option value="">全部</option>
          {["公开展示", "用户未公开", "已下架", "已归档"].map((status) => <option key={status}>{status}</option>)}
        </select></label>
      </>}
      {[
        ["交易方式", "style", ["手工", "EA", "混合", "未核实"]],
        ["账号类型", "type", ["模拟", "实盘", "未核实"]],
        ["策略类型", "strategy", strategyTypes],
      ].map(([label, key, options]) => <label key={key}>{label}
        <select className={control + " mt-1 block w-full"} {...field(key)}>
          <option value="">全部</option>{options.map((option) => <option key={option}>{option}</option>)}
        </select>
      </label>)}
      <label>最大浮亏上限<input type="number" min="0" step="any" className={control + " mt-1 block w-28"} placeholder="账户币种" {...field("loss")} /></label>
      <label>最大净值回撤上限<input type="number" min="0" step="any" className={control + " mt-1 block w-32"} placeholder="%" {...field("drawdown")} /></label>
      <label>排序指标<select className={control + " mt-1 block w-full"} {...field("sort")}>
        {accountSort.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select></label>
      <label>排序方向<select className={control + " mt-1 block w-full"} {...field("direction")}>
        <option value="desc">由高到低</option><option value="asc">由低到高</option>
      </select></label>
      <button type="button" className={control} onClick={() => setFilters(defaultAccountFilters)}>清除筛选</button>
    </div>
    {accounts.length ? <Table columns={columns} accountList>
      {accounts.map((a) => {
        const stats = a.statistics || {};
        const selectAccount = (event) => {
          event.stopPropagation();
          open(a.id);
        };
        const cells = [
          { content: <>
            <button type="button" className="text-left text-cyan-200 hover:underline" onClick={selectAccount}>{a.label}</button>
            <div className="text-xs text-slate-400">{[!isPublic && a.login, a.platform, a.server, a.account_type].filter(Boolean).join(" · ")}</div>
          </> },
          { content: <>{a.style || "未核实"}{Boolean(a.strategy_types?.length) &&
            <div className="text-xs text-slate-400">{a.strategy_types.join(" · ")}</div>}</> },
          { content: a.profit_curve_thumbnail ? <img width="112" height="36" alt="累计已实现收益曲线" loading="lazy"
            src={"data:image/png;base64," + a.profit_curve_thumbnail} /> : "—" },
          { content: value(stats.balance) + (stats.balance != null ? " " + a.currency : ""), title: stats.balance_source },
          { content: value(stats.net_profit) + (stats.net_profit != null ? " " + a.currency : ""), color: numberClass(stats.net_profit) },
          { content: value(stats.trade_days) },
          ...accountRates.map(([key]) => ({ content: pct(stats[key]), color: numberClass(stats[key]) })),
          { content: value(stats.max_loss) + (stats.max_loss != null ? " " + a.currency : ""), color: numberClass(-stats.max_loss) },
          { content: pct(stats.max_drawdown), color: numberClass(-stats.max_drawdown) },
          { content: value(a.score) },
          ...(admin ? [
            { content: a.kind === "curated" ? "我的策略" : a.uploader?.nickname || "观摩用户" },
            { content: accountPublication(a) },
            { content: <button type="button" className={control} onClick={selectAccount}>管理</button> },
          ] : !isPublic ? [{ content: stateLabels[a.state] || "等待数据" }] : []),
        ];
        return <tr role="row" key={a.id} onClick={() => open(a.id)} className="cursor-pointer hover:bg-slate-700/30">
          {cells.map(({ content, color, title: tooltip }, index) =>
            <td role="cell" key={columns[index]} className={color} title={tooltip}>
              {index > 0 && <span className="observer-account-field" aria-hidden="true">{columns[index]}</span>}
              {content}
            </td>)}
        </tr>;
      })}
    </Table> : <p className="text-sm text-slate-300">{entries.length ? "没有符合筛选条件的账号。" : admin ? "暂无观摩账号。" : isPublic ? "暂无公开分析。" : "绑定探针后会自动添加账号。"}</p>}
  </section>;
}

export function Uploader({ uploader, isPublic }) {
  if (!uploader) return null;
  const contacts = Object.entries(uploader.contacts || {}).filter(([key]) => contactLabels[key]);
  return <section className={panel + " space-y-2"}>
    <h2 className="text-lg font-semibold">上传者信息</h2>
    <dl className="flex flex-wrap gap-x-6 gap-y-2 text-sm">
      <div><dt className="text-slate-400">昵称</dt><dd>{uploader.nickname}</dd></div>
      {contacts.map(([key, value]) => <div key={key} className="break-all"><dt className="text-slate-400">{contactLabels[key]}</dt><dd>{value}</dd></div>)}
      {!contacts.length && <div><dt className="text-slate-400">联系方式</dt><dd>{isPublic ? "未公开" : "未填写"}</dd></div>}
    </dl>
  </section>;
}

export function Assessment({ result }) {
  return result && <div className="space-y-3">
    <p aria-label="策略评分" className="text-5xl font-bold tabular-nums text-cyan-200">{result.score ?? "证据不足"}</p>
    {result.scores && <p>盈利 {value(result.scores.profitability)}／45 · 风险 {value(result.scores.tail_risk)}／35 · 执行 {value(result.scores.execution)}／20</p>}
    {[["策略原理", "thesis"], ["优势", "strengths"], ["不足", "weaknesses"], ["结论", "conclusion"], ["数据覆盖", "coverage"]].map(([label, k]) =>
      result[k] && <div key={k}><h3 className="font-semibold">{label}</h3><p className="whitespace-pre-line text-slate-300">{result[k]}</p></div>)}
  </div>;
}

function Publication({ visibility, contacts, ready, saving, onChange }) {
  const [label, setLabel] = useState(visibility?.label || "");
  const [contactFields, setContactFields] = useState(visibility?.contact_fields || []);
  const isPublic = Boolean(visibility?.public);
  return <section className={panel + " space-y-3"}>
    <h3 className="font-semibold">策略公开设置</h3>
    <p className="text-sm text-slate-300">{isPublic && visibility.moderated ? "公开资料已保存，目前处于后台下架状态。"
      : isPublic ? "当前已公开统计和评估快照。" : "当前仅本人可见。"}</p>
    <form className="flex flex-wrap items-end gap-3" onSubmit={(event) => {
      event.preventDefault();
      onChange(true, label, contactFields);
    }}>
      <label className="text-sm">公开名称<input className={control + " mt-1 block w-56 max-w-full"}
        maxLength={60} value={label} onChange={(event) => setLabel(event.target.value)} placeholder="例如：黄金趋势策略" /></label>
      <button className={action} disabled={!ready || saving}>{isPublic ? "更新公开版本" : "公开策略"}</button>
      {isPublic && <button type="button" className={control} disabled={saving} onClick={() => onChange(false, "", [])}>设为私有</button>}
      {Object.keys(contacts || {}).length > 0 && <fieldset className="w-full space-y-2 text-sm">
        <legend className="text-slate-300">公开详情可见的联系方式</legend>
        <div className="flex flex-wrap gap-4">
          {Object.entries(contacts).filter(([key]) => contactLabels[key]).map(([key, value]) =>
            <label className="flex items-center gap-2" key={key}>
              <input type="checkbox" checked={contactFields.includes(key)}
                onChange={(event) => setContactFields(event.target.checked ? [...contactFields, key] : contactFields.filter((field) => field !== key))} />
              {contactLabels[key]} {value}
            </label>)}
        </div>
      </fieldset>}
    </form>
    {isPublic && visibility.id && !visibility.moderated && <Link className="text-sm text-cyan-200 underline" to={"/observer?account=" + visibility.id}>查看公开页面</Link>}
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

  async function recalculate() {
    setError("");
    setBusy(true);
    try {
      const { calculation } = await api("/accounts/" + account + "/recalculate", "POST");
      setDetail((previous) => previous?.report?.account?.id === account ? { ...previous, calculation } : previous);
    } catch (err) { setError(err.message); }
    finally { setBusy(false); }
  }

  async function setVisibility(publicly, label, contactFields) {
    setError("");
    setSavingVisibility(true);
    try {
      const visibility = await api("/accounts/" + account + "/visibility", "PUT", { public: publicly, label, contact_fields: contactFields });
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
  const pageWidth = account ? "max-w-7xl" : "max-w-[96rem]";
  const evalBusy = review?.state === "queued" || review?.state === "running";
  return <main className="min-h-screen bg-slate-950 text-slate-100 pb-24">
    <header className="sticky top-0 z-30 border-b border-white/10 bg-slate-950/95">
      <div className={pageWidth + " mx-auto flex justify-between items-center gap-3 px-4 md:px-8 py-3"}>
        <Link to="/" className="text-sm text-cyan-200">返回无限量化</Link>
        <ObserverUserControls />
      </div>
    </header>
    <div className={pageWidth + " mx-auto px-4 md:px-8 pt-6 space-y-5"}>
      <div className="flex flex-wrap justify-between items-center gap-3">
        <div className="flex flex-wrap items-center gap-3 sm:gap-5">
          <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">观摩账号分析</h1>
          <ObserverGuide />
        </div>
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
          <span role="status" className="text-sm text-slate-300">{isPublic && s ? "公开分析 · 只读" :
            calcState === "running" && detail?.calculation?.phase === "references" ? "正在核对参考报价时间" :
              stateLabels[calcState] || "读取统计中"}</span>
          {!isPublic && s?.summary?.count > 0 && <button className={control}
            disabled={busy || calcState === "queued" || calcState === "running"} onClick={recalculate}>计算历史浮亏</button>}
        </div>
        <Uploader uploader={detail?.uploader} isPublic={isPublic} />
        {s && <Performance key={account} data={s} period={period} setPeriod={setPeriod} assessment={<section className={panel + " space-y-3"}>
          <div className="flex flex-wrap justify-between gap-2">
            <h2 className="text-lg font-semibold">策略评估</h2>
            {!isPublic && <button className={action} disabled={busy || evalBusy || calcState !== "done" || !s?.summary?.count}
              onClick={generateReview}>生成评估</button>}
          </div>
          {!isPublic && <p className="text-sm text-slate-300" role="status">
            {review?.state === "failed" ? "评估未完成，可重新生成。" : evalBusy ? "正在生成评估…" :
              review?.stale ? "此评估基于上一版统计或模型。" : review?.result ? "" : "点击后使用匿名化统计证据生成 AI 评估。"}
          </p>}
          <Assessment result={isPublic ? detail?.review : review?.result} />
        </section>} />}
        {!isPublic && s && <Publication key={account} visibility={detail?.visibility} contacts={detail?.uploader?.contacts} ready={calcState === "done"}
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
