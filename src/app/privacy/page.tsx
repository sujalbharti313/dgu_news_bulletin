import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = {
  title: "Privacy policy",
  description: "What AI//CAMPUS collects, what it does not, and how the newsletter mailbox is used.",
};

const updated = "29 November 2026";

export default function PrivacyPage() {
  return (
    <main id="main">
      <div className="relative overflow-hidden bg-night pb-20 pt-36 text-white">
        <div className="hairline-grid-dark absolute inset-0" aria-hidden />
        <div className="shell relative">
          <p className="eyebrow text-lilac">Privacy policy</p>
          <h1 className="display mt-5 text-[clamp(2.6rem,7vw,5.5rem)]">Privacy at AI//CAMPUS</h1>
          <p className="mt-6 text-white/60">Last updated {updated}</p>
        </div>
      </div>
      <div className="bg-soft pb-24 pt-14">
        <article className="shell max-w-3xl space-y-8 text-lg leading-relaxed text-ink/80">
          <section>
            <h2 className="mb-3 text-2xl font-semibold text-ink">Readers</h2>
            <p>
              Reading AI//CAMPUS needs no account. The website sets no tracking or advertising cookies and uses no
              analytics service. Our hosting provider keeps standard technical request logs (such as IP address and time)
              for security and reliability; we do not use them to identify readers.
            </p>
          </section>
          <section>
            <h2 className="mb-3 text-2xl font-semibold text-ink">Editors</h2>
            <p>
              The editor sign-in at /admin is for the bulletin&apos;s editors only. We store the editor&apos;s email address
              and a record of their editorial actions (edits, approvals, publications) to keep an audit trail. The
              sign-in session is kept in the browser tab and is not shared.
            </p>
          </section>
          <section>
            <h2 className="mb-3 text-2xl font-semibold text-ink">Newsletter mailbox and Google data</h2>
            <p>
              AI//CAMPUS connects to one Gmail mailbox that belongs to the project and receives AI newsletters. It uses
              Google&apos;s read-only Gmail permission (<code>gmail.readonly</code>) to find those newsletters and take
              the links to news articles from them. It cannot send, delete or change email. Only article titles, links
              and short descriptions from newsletters are stored, plus message IDs so the same email is not read twice;
              other email is ignored. Data from Gmail is never sold,
              shared for advertising, or used to train AI models. Use of information received from Google APIs follows
              the{" "}
              <a
                href="https://developers.google.com/terms/api-services-user-data-policy"
                target="_blank"
                rel="noopener noreferrer"
                className="text-purple underline"
              >
                Google API Services User Data Policy
              </a>
              , including the Limited Use requirements.
            </p>
          </section>
          <section>
            <h2 className="mb-3 text-2xl font-semibold text-ink">News content and AI</h2>
            <p>
              Stories are summaries of public articles, written with the help of Google Gemini and reviewed by an editor
              before publication. Every story links to its original source. No personal data about readers is sent to
              the AI service.
            </p>
          </section>
          <section>
            <h2 className="mb-3 text-2xl font-semibold text-ink">Storage and retention</h2>
            <p>
              Data is stored in a managed database (Supabase). Working data used to prepare an edition is deleted
              automatically some weeks after the edition is published; published editions are kept as the public
              archive.
            </p>
          </section>
          <section>
            <h2 className="mb-3 text-2xl font-semibold text-ink">Contact</h2>
            <p>
              Questions or requests about this policy:{" "}
              <a href="mailto:ainewsdgu@gmail.com" className="text-purple underline">
                ainewsdgu@gmail.com
              </a>
              .
            </p>
          </section>
          <p>
            <Link href="/" className="text-purple underline">
              Back to this week&apos;s edition
            </Link>
          </p>
        </article>
      </div>
    </main>
  );
}
