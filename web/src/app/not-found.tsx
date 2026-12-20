import Link from "next/link";

export default function NotFound() {
  return (
    <div className="empty">
      <h1>Page not found</h1>
      <p>
        <Link href="/">Go home</Link>
      </p>
    </div>
  );
}
