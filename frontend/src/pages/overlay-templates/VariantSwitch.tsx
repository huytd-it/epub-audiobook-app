import React from "react";
import { Button } from "@/components/ui/button";
import { OverlayVariant } from "@/pages/book-detail/overlayTemplates";

const VARIANTS: { value: OverlayVariant; label: string }[] = [
  { value: "thumbnail", label: "Thumbnail 16:9" },
  { value: "podcast", label: "Bìa podcast 1:1" },
];

export function VariantSwitch({ value, onChange }: { value: OverlayVariant; onChange: (value: OverlayVariant) => void }) {
  return (
    <div className="flex gap-1.5" role="group" aria-label="Khung hình">
      {VARIANTS.map((item) => (
        <Button key={item.value} type="button" size="sm" variant={value === item.value ? "default" : "outline"} aria-pressed={value === item.value} onClick={() => onChange(item.value)}>
          {item.label}
        </Button>
      ))}
    </div>
  );
}