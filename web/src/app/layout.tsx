import type { Metadata, Viewport } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import Link from "next/link";

import { ThemeToggle } from "@/components/theme-toggle";

import "./globals.css";

const geistSans = Geist({ variable: "--font-geist-sans", subsets: ["latin"] });
const geistMono = Geist_Mono({ variable: "--font-geist-mono", subsets: ["latin"] });

export const metadata: Metadata = {
  title: { default: "tripwire: CRE buying signals", template: "%s · tripwire" },
  description:
    "See which commercial real estate firms are about to buy, before they announce it. Hiring, deals, funds and new leaders from public sources, scored daily, every claim linked to its source.",
};

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#fafaf9" },
    { media: "(prefers-color-scheme: dark)", color: "#0c0a09" },
  ],
};

// Runs before the first paint: ?theme=light|dark (one view, not saved: screenshots, shared links),
// else the saved theme, else the system setting (no flash).
const THEME_SCRIPT = `try{var q=new URLSearchParams(location.search).get("theme");var t=q==="light"||q==="dark"?q:localStorage.getItem("theme");var d=t?t==="dark":matchMedia("(prefers-color-scheme: dark)").matches;document.documentElement.classList.toggle("dark",d)}catch(e){}`;

const NAV = [
  { href: "/ask", label: "Ask" },
  { href: "/dashboard", label: "Dashboard" },
  { href: "/lookup", label: "Lookup" },
  { href: "/how", label: "How it works" },
  { href: "/health", label: "Health" },
];

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" suppressHydrationWarning className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} />
      </head>
      <body className="flex min-h-full flex-col">
        <header className="sticky top-0 z-20 border-b border-border bg-bg/85 backdrop-blur">
          <nav className="mx-auto flex h-12 max-w-6xl items-center gap-1 px-4" aria-label="Main">
            <Link href="/" className="mr-3 flex items-center gap-2 font-semibold tracking-tight">
              <span aria-hidden className="inline-block h-2.5 w-2.5 rounded-sm bg-accent-strong" />
              tripwire
            </Link>
            <div className="flex flex-1 items-center gap-0.5 overflow-x-auto">
              {NAV.map((n) => (
                <Link
                  key={n.href}
                  href={n.href}
                  className="rounded-md px-2.5 py-1.5 text-sm text-muted transition-colors duration-150 hover:bg-surface-2 hover:text-text"
                >
                  {n.label}
                </Link>
              ))}
            </div>
            <ThemeToggle />
          </nav>
        </header>
        <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-8">{children}</main>
        <footer className="border-t border-border">
          <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-2 px-4 py-5 text-xs text-faint">
            <span>Public data only: SEC filings, company job boards, press releases. Companies only, never people.</span>
            <a href="https://github.com/akshayiyer23/tripwire" className="hover:text-accent" target="_blank" rel="noopener noreferrer">
              Source on GitHub
            </a>
          </div>
        </footer>
      </body>
    </html>
  );
}
