import React from "react";
import { Link } from "react-router-dom";
import { useLang } from "@/context/LanguageContext";
import { useHref } from "@/components/VersionSwitcher";
import { ArrowRight } from "lucide-react";
import ObserverStrategies from "@/components/ObserverStrategies";

export default function EASection() {
  const { t } = useLang();
  const href = useHref();

  return (
    <section id="ea" data-testid="ea-section" className="relative py-24 md:py-32 bg-obsidian-800/60">
      <div className="max-w-7xl mx-auto px-6 md:px-10">
        <div className="max-w-3xl mb-14 flex items-end justify-between gap-6">
          <div>
            <div className="section-label mb-3">{t.ea.label}</div>
            <h2 className="font-display text-4xl md:text-5xl font-bold tracking-tight text-gradient-gold">
              {t.ea.title}
            </h2>
            <p className="mt-4 text-gray-400">{t.ea.subtitle}</p>
          </div>
          <Link
            to={href("/ea")}
            data-testid="ea-view-all"
            className="hidden md:inline-flex items-center gap-1.5 px-4 py-2 rounded-full border border-gold/40 text-gold hover:bg-gold/10 text-sm font-medium shrink-0 whitespace-nowrap"
          >
            {t.ea.viewAll} <ArrowRight size={14} />
          </Link>
        </div>

        <ObserverStrategies />
      </div>
    </section>
  );
}
