/**
 * Derives the home page's Research radar, India × AI and Career signal content from the stories of the current
 * published edition, so those sections change every week. Pure functions (unit tested with `npm test`).
 * Nothing is invented: every item comes from a story's own approved fields and links back to it.
 */

import type { Story } from "./types.ts";

/** Research picks of the week: stories filed under Research, or whose source is an arXiv paper. */
export function weeklyResearch(stories: Story[]): Story[] {
  return stories.filter((s) => s.topic === "research" || isArxiv(s.sourceUrl));
}

/** India-related picks: stories filed under India × AI, or whose headline or summary names India. */
export function weeklyIndia(stories: Story[]): Story[] {
  return stories.filter((s) => s.topic === "india" || /\bIndia(n|'s|’s)?\b/.test(`${s.headline} ${s.dek}`));
}

export interface WeeklySignal {
  id: string;
  kind: "skill" | "project";
  title: string;
  description: string;
  /** The story this suggestion comes from. */
  storySlug: string;
  storyHeadline: string;
}

/**
 * Skills: the "what to explore" items most often named across this week's stories (ties keep story order).
 * Projects: each story's build idea, one per story, split into a title and a description at the first colon.
 */
export function weeklySignals(stories: Story[], maxSkills = 4, maxProjects = 3): WeeklySignal[] {
  const skills = new Map<string, { label: string; count: number; first: Story }>();
  for (const story of stories) {
    const seen = new Set<string>();
    for (const raw of story.impact.explore) {
      const label = raw.trim();
      const key = label.toLowerCase();
      if (!label || seen.has(key)) continue;
      seen.add(key);
      const entry = skills.get(key);
      if (entry) entry.count += 1;
      else skills.set(key, { label, count: 1, first: story });
    }
  }
  const total = stories.length;
  const topSkills = [...skills.values()]
    .map((s, order) => ({ ...s, order }))
    .sort((a, b) => b.count - a.count || a.order - b.order)
    .slice(0, maxSkills)
    .map<WeeklySignal>((s) => ({
      id: `skill-${s.label.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`,
      kind: "skill",
      title: s.label,
      description:
        s.count > 1
          ? `Named in ${s.count} of this week’s ${total} stories as something worth exploring.`
          : "Named in this week’s stories as something worth exploring.",
      storySlug: s.first.slug,
      storyHeadline: s.first.headline,
    }));

  const projects: WeeklySignal[] = [];
  for (const story of stories) {
    const idea = story.impact.buildIdea.trim();
    if (!idea) continue;
    const colon = idea.indexOf(":");
    const hasTitle = colon > 0 && colon <= 80;
    projects.push({
      id: `project-${story.slug}`,
      kind: "project",
      title: hasTitle ? idea.slice(0, colon).trim() : story.headline,
      description: hasTitle ? idea.slice(colon + 1).trim() : idea,
      storySlug: story.slug,
      storyHeadline: story.headline,
    });
    if (projects.length >= maxProjects) break;
  }
  return [...topSkills, ...projects];
}

function isArxiv(url: string | null): boolean {
  if (!url) return false;
  try {
    const host = new URL(url).hostname.toLowerCase();
    return host === "arxiv.org" || host.endsWith(".arxiv.org");
  } catch {
    return false;
  }
}
