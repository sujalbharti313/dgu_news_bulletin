import assert from "node:assert/strict";
import { test } from "node:test";
import type { Story } from "./types.ts";
import { weeklyIndia, weeklyResearch, weeklySignals } from "./weekly.ts";

function story(slug: string, over: Partial<Story> = {}, explore: string[] = [], buildIdea = ""): Story {
  return {
    slug,
    provenance: "live",
    editionId: "e1",
    headline: `Headline ${slug}`,
    dek: "A summary.",
    body: ["First paragraph."],
    topic: "models",
    sourceName: "Source",
    sourceUrl: "https://example.com/a",
    publishedAt: "2026-11-24",
    readingMinutes: 3,
    impact: { whyItMatters: "Because.", explore, buildIdea, disciplines: [] },
    ...over,
  };
}

test("research picks are Research stories or arXiv papers", () => {
  const stories = [
    story("a", { topic: "research" }),
    story("b", { topic: "policy", sourceUrl: "https://arxiv.org/abs/2611.21832" }),
    story("c", { sourceUrl: "https://notarxiv.org.example.com/x" }),
    story("d", { sourceUrl: null }),
  ];
  assert.deepEqual(weeklyResearch(stories).map((s) => s.slug), ["a", "b"]);
});

test("India picks need the India topic or India named in the headline or summary", () => {
  const stories = [
    story("a", { topic: "india" }),
    story("b", { headline: "IndiaAI Mission opens compute" }), // not the word India on its own
    story("c", { dek: "Indian universities get new GPUs." }),
    story("d", { headline: "Bhashini adds languages in India" }),
    story("e"),
  ];
  assert.deepEqual(weeklyIndia(stories).map((s) => s.slug), ["a", "c", "d"]);
});

test("skills are ranked by how many stories name them, once per story, ties in story order", () => {
  const stories = [
    story("a", {}, ["Python", "PyTorch", "python"]),
    story("b", {}, ["BM25", "Python"]),
    story("c", {}, ["PyTorch", "Python", "SQLite"]),
  ];
  const skills = weeklySignals(stories).filter((s) => s.kind === "skill");
  assert.deepEqual(skills.map((s) => s.title), ["Python", "PyTorch", "BM25", "SQLite"]);
  assert.match(skills[0].description, /Named in 3 of this week’s 3 stories/);
  assert.equal(skills[2].storySlug, "b");
});

test("project ideas come from build ideas, split at the first colon, one per story", () => {
  const stories = [
    story("a", {}, [], "Minimal RAG Memory Agent: Build an agent that remembers."),
    story("b", {}, [], "Build a tool without a title"),
    story("c", {}, [], ""),
    story("d", {}, [], "Third: idea"),
    story("e", {}, [], "Fourth: idea"),
  ];
  const projects = weeklySignals(stories).filter((s) => s.kind === "project");
  assert.equal(projects.length, 3);
  assert.deepEqual(projects[0], {
    id: "project-a",
    kind: "project",
    title: "Minimal RAG Memory Agent",
    description: "Build an agent that remembers.",
    storySlug: "a",
    storyHeadline: "Headline a",
  });
  assert.equal(projects[1].title, "Headline b");
  assert.equal(projects[1].description, "Build a tool without a title");
  assert.equal(projects[2].storySlug, "d");
});

test("no stories means no weekly signals", () => {
  assert.deepEqual(weeklySignals([]), []);
});
