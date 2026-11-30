export function PlaceholderPage({ title }: { title: string }) {
  return (
    <section className="flex flex-col gap-3 py-12 md:py-20">
      <h1 className="font-serif text-3xl font-semibold tracking-tight md:text-5xl">
        {title}
      </h1>
      <p className="text-base text-muted">Coming soon.</p>
    </section>
  );
}
