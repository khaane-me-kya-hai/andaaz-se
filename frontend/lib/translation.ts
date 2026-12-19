import type { Evidence } from "./contracts";

export interface CalibrationInput {
  name: string;
  aliases: string[];
  capacity: string;
  unit: "ml" | "l";
  method: string;
  confirmed: boolean;
}

export interface Calibration extends CalibrationInput {
  id: string;
  version: number;
  updated_at: string;
}

export interface CalibrationRef { utensil_id: string; version: number }
export interface SourceSelection extends CalibrationRef { claim_id: string }

export interface CalibrationBasis extends CalibrationRef {
  name: string;
  capacity: string;
  unit: "ml" | "l";
  method: string;
  confirmed_by: string;
  confirmed_at: string;
}

export interface Measurement {
  low: string;
  high: string | null;
  unit: string;
  precision: "exact" | "estimate" | "range" | "estimated_range";
  rounded: boolean;
}

export interface MeasurementAdaptation {
  claim_id: string;
  ingredient_id: string;
  original: string;
  source: "expert" | "recording" | "unconfirmed";
  evidence: Evidence[];
  standard: Measurement | null;
  adapted: Measurement | null;
  source_calibration: CalibrationBasis | null;
  reason: "qualitative" | "unconfirmed" | "unsupported_expression" | "source_calibration_required" | "incompatible_units" | null;
}

export interface Translation {
  revision_id: string;
  target: CalibrationBasis | null;
  scale_factor: number;
  measurements: MeasurementAdaptation[];
}

export function calibrationRef(item: Calibration): CalibrationRef {
  return { utensil_id: item.id, version: item.version };
}

export function readCalibration(form: FormData): CalibrationInput {
  const value = (field: string) => String(form.get(field) ?? "").trim();
  return {
    name: value("name"),
    aliases: value("aliases").split(",").map((alias) => alias.trim()).filter(Boolean),
    capacity: value("capacity"),
    unit: value("unit") === "l" ? "l" : "ml",
    method: value("method"),
    confirmed: form.get("confirmed") === "on",
  };
}

export function formatMeasurement(quantity: Measurement, personal = false) {
  const amount = quantity.high === null ? quantity.low : quantity.low + "–" + quantity.high;
  const approximate = quantity.rounded || quantity.precision === "estimate" || quantity.precision === "estimated_range";
  return (approximate ? "About " : "") + amount + (personal ? " of " : " ") + quantity.unit;
}

export const adaptationReasons: Record<NonNullable<MeasurementAdaptation["reason"]>, string> = {
  qualitative: "Use the original wording and cooking cues. This expression has no confirmed numeric amount.",
  unconfirmed: "Needs expert clarification before it can be converted.",
  unsupported_expression: "The confirmed wording has no single supported amount or range to convert.",
  source_calibration_required: "This recipe revision has no confirmed source utensil calibration for this amount.",
  incompatible_units: "This is a mass measurement. It can be shown in grams, but a volume utensil requires ingredient-specific conversion data.",
};
