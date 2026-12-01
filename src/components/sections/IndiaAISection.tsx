import Link from "next/link";
import { Reveal } from "@/components/motion/Reveal";
import { ExternalLink } from "@/components/ui/ExternalLink";
import { formatDate } from "@/lib/format";
import type { IndiaEntry, Story } from "@/lib/types";

/** India-related stories from this week's edition (when there are any) above the fixed ecosystem guide. */
export function IndiaAISection({ entries, weekly = [] }: { entries: IndiaEntry[]; weekly?: Story[] }) {
  return (
    <section id="india" aria-labelledby="india-title" className="relative overflow-hidden bg-white py-24 sm:py-32">
      <div className="shell grid gap-14 lg:grid-cols-12">
        <div className="lg:col-span-5">
          <div className="lg:sticky lg:top-28">
            <p className="eyebrow flex items-center gap-3 text-purple">
              <span className="text-ink-muted">05</span>
              <span className="h-px w-8 bg-purple/30" aria-hidden />
              India × AI
            </p>
            <h2 id="india-title" className="display mt-5 text-[clamp(4rem,11vw,9rem)] leading-[0.85] text-purple">
              India
              <span className="block text-ink">
                <span className="text-yellow [-webkit-text-stroke:2px_var(--dbs-ink)]">×</span> AI
              </span>
            </h2>
            <p className="mt-8 max-w-md text-lg leading-relaxed text-ink-muted">
              Who is building AI for India’s languages, infrastructure and public services.{" "}
              {weekly.length > 0
                ? "This week’s India-related stories come first, then the organisations to know, each linking to its own site."
                : "No India-related story made this week’s edition, so here are the organisations to know, each linking to its own site."}
            </p>
          </div>
        </div>

        <div className="lg:col-span-7">
        {weekly.length > 0 && (
          <div className="mb-12">
            <p className="eyebrow text-ink">This week in India × AI</p>
            <ol className="mt-4">
              {weekly.map((story) => (
                <Reveal as="li" key={story.slug} className="border-t border-line py-6 last:border-b">
                  <Link href={`/stories/${story.slug}`} className="group block on-light">
                    <span className="text-sm text-ink-muted">
                      {story.sourceName} · <time dateTime={story.publishedAt}>{formatDate(story.publishedAt)}</time>
                    </span>
                    <span className="display mt-2 block text-[clamp(1.5rem,3vw,2.25rem)] leading-tight text-ink transition-colors group-hover:text-purple">
                      {story.headline}
                    </span>
                    <span className="mt-2 block max-w-[52ch] leading-relaxed text-ink-muted">{story.dek}</span>
                  </Link>
                </Reveal>
              ))}
            </ol>
            <p className="eyebrow mt-12 text-ink">Organisations to know</p>
          </div>
        )}
        <ol>
          {entries.map((entry, i) => (
            <Reveal as="li" key={entry.id} delay={i * 0.05} className="group border-t border-line py-8 last:border-b">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <span className="eyebrow rounded-full bg-deep px-3 py-1 text-white">{entry.kind}</span>
                <span className="text-sm text-ink-muted">{entry.focus}</span>
              </div>
              <h3 className="display mt-5 text-[clamp(2rem,4vw,3rem)] text-ink transition-colors group-hover:text-purple">{entry.name}</h3>
              <p className="mt-3 max-w-[52ch] leading-relaxed text-ink-muted">{entry.description}</p>
              <ExternalLink href={entry.url} className="mt-4 text-sm font-medium text-purple on-light">
                {new URL(entry.url).hostname.replace(/^www\./, "")}
              </ExternalLink>
            </Reveal>
          ))}
        </ol>
        </div>
      </div>
    </section>
  );
}
