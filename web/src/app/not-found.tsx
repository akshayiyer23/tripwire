import Link from "next/link";

export default function NotFound() {
  return (
    <div className="max-w-xl">
      <h1 className="text-2xl font-semibold tracking-tight">Not found</h1>
      <p className="mt-3 text-muted">That page or firm isn&apos;t on the list. <Link href="/dashboard" className="text-accent hover:underline">Browse all firms</Link>.</p>
    </div>
  );
}
