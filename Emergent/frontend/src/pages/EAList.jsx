import React, { useState } from "react";
import { Link } from "react-router-dom";
import {
  Search,
} from "lucide-react";
import { useLang } from "@/context/LanguageContext";
import VersionSwitcher, { useVariant, useHref } from "@/components/VersionSwitcher";
import { Input } from "@/components/ui/input";
import ObserverStrategies from "@/components/ObserverStrategies";
import SiteAccountActions from "@/components/SiteAccountActions";

const sf = "-apple-system, BlinkMacSystemFont, 'SF Pro Display', 'SF Pro Text', 'Helvetica Neue', 'PingFang SC', 'Microsoft YaHei', Arial, sans-serif";

function ListNav({ variant, homeHref }) {
  const isApple = variant === "apple";
  return (
    <header
      className={`fixed top-0 inset-x-0 z-40 border-b ${
        isApple ? "bg-white/80 backdrop-blur-xl border-black/5" : "glass-strong border-white/10"
      }`}
      style={isApple ? { fontFamily: sf } : undefined}
    >
      <div className="max-w-7xl mx-auto px-6 md:px-10 h-16 flex items-center justify-between">
        <Link to={homeHref} className="flex items-center gap-3" data-testid="list-home-link">
          <div className={`w-9 h-9 rounded-md flex items-center justify-center font-display font-black text-lg ${
            isApple ? "bg-black text-white" : "bg-gradient-to-br from-gold-300 to-gold-700 text-black"
          }`}>∞</div>
          <div className="leading-tight text-left">
            <div className={`font-display font-bold text-base tracking-tight ${isApple ? "text-black" : "text-white"}`}>无限量化</div>
            <div className={`font-mono text-[10px] tracking-[0.25em] uppercase ${isApple ? "text-[#0071E3]" : "text-cyan2"}`}>MetaTrader</div>
          </div>
        </Link>
        <div className="flex items-center gap-3">
          <div className="hidden md:block"><VersionSwitcher dark={!isApple} /></div>
          <SiteAccountActions isApple={isApple} />
        </div>
      </div>
    </header>
  );
}

const PLATFORMS = ["All", "MT4", "MT5"];

function Chip({ active, onClick, label, testid, isApple }) {
  const base = "px-3.5 py-1.5 rounded-full text-xs font-mono tracking-widest uppercase border transition-all";
  if (isApple) {
    return (
      <button
        onClick={onClick}
        data-testid={testid}
        className={`${base} ${
          active
            ? "bg-[#0071E3] text-white border-[#0071E3]"
            : "border-black/15 text-black/70 hover:border-[#0071E3]/60 hover:text-black"
        }`}
      >
        {label}
      </button>
    );
  }
  return (
    <button
      onClick={onClick}
      data-testid={testid}
      className={`${base} ${
        active ? "bg-gold text-black border-gold" : "border-white/15 text-gray-300 hover:border-cyan2/50 hover:text-white"
      }`}
    >
      {label}
    </button>
  );
}

export default function EAList() {
  const { lang, t } = useLang();
  const variant = useVariant();
  const href = useHref();
  const isApple = variant === "apple";
  const [q, setQ] = useState("");
  const [platform, setPlatform] = useState("All");

  return (
    <div
      className={isApple ? "min-h-screen bg-[#FBFBFD] text-black" : "min-h-screen bg-obsidian-900 text-white"}
      style={isApple ? { fontFamily: sf } : undefined}
      data-testid="ea-list-page"
    >
      <ListNav variant={variant} homeHref={href("/")} />

      <h1 className={`mx-auto max-w-7xl px-6 pt-24 text-4xl font-bold md:px-10 ${isApple ? "text-black" : "text-gradient-gold"}`}>
        {lang === "zh" ? t.ea.title : "All EA Strategies"}
      </h1>

      {/* Filter bar */}
      <section className="max-w-7xl mx-auto px-6 md:px-10 mt-10">
        <div className={`rounded-2xl p-5 flex flex-col md:flex-row md:items-center gap-4 ${
          isApple
            ? "bg-white border border-black/5 shadow-[0_6px_30px_-12px_rgba(0,0,0,0.1)]"
            : "glass"
        }`}>
          <div className="relative flex-1 min-w-0">
            <Search size={14} className={`absolute left-3 top-1/2 -translate-y-1/2 ${isApple ? "text-black/40" : "text-gray-400"}`} />
            <Input
              data-testid="ea-search-input"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder={t.ea.searchPlaceholder}
              className={isApple
                ? "pl-8 bg-white border-black/10 text-black placeholder:text-black/40"
                : "pl-8 bg-white/5 border-white/10 text-white"}
            />
          </div>
          <div className="flex items-center gap-2 flex-wrap">
            <span className={`font-mono text-[10px] tracking-widest uppercase mr-1 ${isApple ? "text-black/50" : "text-gray-500"}`}>{t.ea.filterPlatform}</span>
            {PLATFORMS.map((p) => (
              <Chip key={p} isApple={isApple} testid={`ea-filter-platform-${p}`} active={platform === p} onClick={() => setPlatform(p)} label={p} />
            ))}
          </div>
        </div>
      </section>

      {/* 统一从观摩账号生成策略卡 */}
      <ObserverStrategies isApple={isApple} query={q} platform={platform} className="mx-auto mt-10 max-w-7xl px-6 pb-24 md:px-10" />
    </div>
  );
}
