"use client";

import { useMutation } from "@tanstack/react-query";
import { Clipboard } from "lucide-react";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { importErrorMessage, startImport } from "@/lib/imports/requests";

import { RecipeTextForm } from "./recipe-text-form";

const START_FAILED = "Could not start the import. Check your connection and try again.";

export function ImportEntry() {
  const router = useRouter();
  const urlInput = useRef<HTMLInputElement>(null);
  const [url, setUrl] = useState("");
  const [text, setText] = useState("");
  const [urlError, setUrlError] = useState<string | null>(null);
  const [clipboardHint, setClipboardHint] = useState("");
  const start = useMutation({
    mutationFn: startImport,
    onSuccess: ({ job_id }) => router.push(`/import/${encodeURIComponent(job_id)}/review`),
  });
  const busy = start.isPending || start.isSuccess;
  const urlRequest = start.variables && "url" in start.variables;
  const requestError = start.isError ? importErrorMessage(start.error, START_FAILED) : null;

  async function pasteUrl() {
    setClipboardHint("");
    try {
      const value = (await navigator.clipboard.readText()).trim();
      if (value) {
        setUrl(value);
        setUrlError(null);
      } else {
        setClipboardHint("The clipboard is empty. Copy a recipe link first.");
      }
    } catch {
      setClipboardHint("Use your device’s paste command in the recipe link field.");
    }
    urlInput.current?.focus();
  }

  return (
    <div className="flex flex-col gap-5">
      <Card>
        <CardContent>
          <form
            noValidate
            className="flex flex-col gap-3"
            onSubmit={(event) => {
              event.preventDefault();
              if (busy) return;
              const value = url.trim();
              const parsed = URL.canParse(value) ? new URL(value) : null;
              if (!parsed || !["http:", "https:"].includes(parsed.protocol) || value.length > 2048) {
                setUrlError("Enter a complete http or https link up to 2,048 characters.");
                urlInput.current?.focus();
                return;
              }
              setUrlError(null);
              start.mutate({ url: value });
            }}
          >
            <label htmlFor="import-url" className="font-serif text-xl font-semibold">Recipe link</label>
            <p id="import-url-hint" className="text-sm text-muted">
              Paste a link from TikTok, Instagram, Facebook, YouTube, or a recipe website.
            </p>
            <div className="flex flex-col gap-3 sm:flex-row">
              <Input
                ref={urlInput}
                id="import-url"
                type="url"
                name="url"
                autoComplete="off"
                autoCapitalize="none"
                inputMode="url"
                placeholder="https://"
                required
                disabled={busy}
                aria-invalid={Boolean(urlError)}
                aria-describedby={urlError ? "import-url-hint import-url-error" : "import-url-hint"}
                className="h-11 text-base"
                value={url}
                onChange={(event) => {
                  setUrl(event.target.value);
                  setUrlError(null);
                  setClipboardHint("");
                  if (urlRequest && start.isError) start.reset();
                }}
              />
              <Button type="button" variant="outline" onClick={pasteUrl} disabled={busy}>
                <Clipboard aria-hidden="true" />
                Paste link
              </Button>
              <Button type="submit" disabled={busy}>
                {busy && urlRequest ? "Starting…" : "Import link"}
              </Button>
            </div>
            {urlError || (urlRequest && requestError) ? (
              <p id="import-url-error" role="alert" className="text-sm text-accent">
                {urlError ?? requestError}
              </p>
            ) : null}
            <p role="status" className={clipboardHint ? "text-sm text-muted" : "sr-only"}>{clipboardHint}</p>
          </form>
        </CardContent>
      </Card>

      <Card id="recipe-text" className="scroll-mt-6">
        <CardContent className="flex flex-col gap-3">
          <h2 className="font-serif text-xl font-semibold">Import from text</h2>
          <RecipeTextForm
            text={text}
            onChange={(value) => {
              setText(value);
              if (!urlRequest && start.isError) start.reset();
            }}
            onSubmit={(value) => start.mutate({ text: value })}
            label="Import text"
            pending={busy && !urlRequest}
            disabled={busy}
            error={urlRequest ? null : requestError}
          />
        </CardContent>
      </Card>
    </div>
  );
}
