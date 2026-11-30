import { useEffect, useId, useRef, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { PantryAmount } from "@/lib/pantry/requests";

export function AmountForm({
  amount,
  label,
  busy,
  error,
  onSave,
  onCancel,
}: {
  amount?: PantryAmount;
  label: string;
  busy: boolean;
  error: string;
  onSave: (amount: PantryAmount) => void;
  onCancel: () => void;
}) {
  const id = useId();
  const quantityInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    quantityInput.current?.focus();
  }, []);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const fields = new FormData(event.currentTarget);
    const quantity = fields.get("quantity") as string;
    const unit = (fields.get("unit") as string).trim();
    onSave({ quantity: quantity === "" ? null : Number(quantity), unit: unit || null });
  }

  return (
    <form aria-label={label} onSubmit={submit} className="space-y-3">
      <p id={`${id}-help`} className="text-sm text-muted">
        Leave the quantity blank if you have some on hand.
      </p>
      <fieldset disabled={busy} className="space-y-3">
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="grid gap-1.5 text-sm font-medium">
            Quantity (optional)
            <Input
              ref={quantityInput}
              name="quantity"
              type="number"
              inputMode="decimal"
              min={0}
              max={9999999}
              step={0.001}
              defaultValue={amount?.quantity ?? ""}
              aria-describedby={`${id}-help`}
            />
          </label>
          <label className="grid gap-1.5 text-sm font-medium">
            Unit (optional)
            <Input name="unit" maxLength={32} defaultValue={amount?.unit ?? ""} placeholder="e.g. cups" />
          </label>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button type="submit">{label}</Button>
          <Button type="button" variant="ghost" onClick={onCancel}>Cancel</Button>
        </div>
      </fieldset>
      {error && <p role="alert" className="text-sm text-accent">{error}</p>}
    </form>
  );
}
