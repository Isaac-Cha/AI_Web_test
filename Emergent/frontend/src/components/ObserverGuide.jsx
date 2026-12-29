import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { BookOpen, ChevronLeft, ChevronRight, Download } from "lucide-react";
import { Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import guide from "./observerGuide.json";

const labels = ["下载", "安装", "绑定", "同步"];
const stepButton = "inline-flex items-center gap-1 rounded-md px-3 py-2 text-sm font-medium";

function GuidePages({ close }) {
  const [index, setIndex] = useState(0);
  const section = guide.sections[index];
  const last = index === guide.sections.length - 1;
  return <>
    <div className="border-b border-slate-700 px-4 pt-4 sm:px-6">
      <div className="flex items-center justify-between gap-2 pr-8">
        <DialogTitle className="leading-6">观摩账号使用指南</DialogTitle>
        <a className="inline-flex shrink-0 items-center gap-1 text-sm text-cyan-300 hover:underline"
          href="/guides/observer-mt5.pdf" download="探针安装与历史数据导入指南.pdf">
          <Download size={15} aria-hidden="true" />下载 PDF
        </a>
      </div>
      <DialogDescription className="sr-only">{guide.title}。点击截图可在新窗口查看原图。</DialogDescription>
      <nav className="mt-3 grid grid-cols-4 gap-1" aria-label="导入步骤">
        {labels.map((label, i) => <button type="button" key={label} onClick={() => setIndex(i)}
          aria-current={i === index ? "step" : undefined}
          className={"border-b-2 py-2 text-sm " + (i === index ? "border-cyan-300 font-semibold text-cyan-200" : "border-transparent text-slate-300 hover:text-white")}>
          {i + 1} {label}
        </button>)}
      </nav>
    </div>
    <article key={index} tabIndex={0} aria-label={section.title}
      className="min-h-0 min-w-0 overflow-y-auto overscroll-contain bg-slate-50 px-4 py-5 text-slate-800 sm:px-7 sm:py-6">
      <h3 className="text-lg font-semibold text-slate-950 sm:text-xl">{section.title}</h3>
      {index === 0 && <p className="mt-3 rounded-lg bg-cyan-50 p-3 text-sm leading-6 text-teal-900">{guide.intro}</p>}
      {section.blocks.map((item, i) => {
        if (typeof item === "string") return <p key={i} className="mt-4 text-[15px] leading-7 [overflow-wrap:anywhere]">{item}</p>;
        const src = "/article-assets/" + item.image;
        return <figure key={i} className="mt-3">
          <a href={src} target="_blank" rel="noreferrer" className="block cursor-zoom-in" aria-label={"查看大图 " + item.caption}>
            <img src={src} alt={item.caption} className="mx-auto h-auto max-w-full rounded-lg border border-slate-200" />
          </a>
          <figcaption className="mt-2 text-center text-xs leading-5 text-slate-600">{item.caption}</figcaption>
        </figure>;
      })}
    </article>
    <div className="flex items-center justify-between gap-1 border-t border-slate-700 px-3 py-3 sm:px-6">
      <button type="button" className={stepButton + " text-slate-200 disabled:opacity-40"} disabled={!index}
        onClick={() => setIndex(index - 1)}><ChevronLeft size={16} aria-hidden="true" />上一步</button>
      <span className="text-sm text-slate-300" aria-live="polite">{index + 1} / {guide.sections.length}</span>
      <button type="button" className={stepButton + " bg-cyan-300 text-slate-950 hover:bg-cyan-200"}
        onClick={() => last ? close() : setIndex(index + 1)}>
        {last ? "完成" : "下一步"}{!last && <ChevronRight size={16} aria-hidden="true" />}
      </button>
    </div>
  </>;
}

export default function ObserverGuide() {
  const [params, setParams] = useSearchParams();
  function changeOpen(open) {
    const next = new URLSearchParams(params);
    if (open) next.set("guide", "1");
    else next.delete("guide");
    setParams(next, { replace: true, preventScrollReset: true });
  }
  return <Dialog open={params.get("guide") === "1"} onOpenChange={changeOpen}>
    <DialogTrigger asChild>
      <button type="button" className="inline-flex shrink-0 items-center gap-1.5 rounded-md border border-cyan-300/40 bg-cyan-300/10 px-3 py-2 text-sm font-medium text-cyan-200 transition-colors hover:border-cyan-300 hover:bg-cyan-300/20">
        <BookOpen size={16} aria-hidden="true" />使用指南
      </button>
    </DialogTrigger>
    <DialogContent className="h-[92dvh] max-h-[960px] w-[96vw] max-w-4xl grid-rows-[auto_minmax(0,1fr)_auto] gap-0 overflow-hidden rounded-xl border-slate-700 bg-slate-900 p-0 text-slate-100">
      <GuidePages close={() => changeOpen(false)} />
    </DialogContent>
  </Dialog>;
}
