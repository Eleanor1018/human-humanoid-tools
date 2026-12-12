import { Field, fieldClass } from "@/components/Field";
import { useLocaleText } from "@/LocaleProvider";

export type FraxContactMode = "off" | "support" | "hierarchical";

export function FraxContactField({
  value,
  onChange,
  disabled,
  scene = false,
  legacy,
}: {
  value: FraxContactMode | "";
  onChange: (mode: FraxContactMode | "") => void;
  disabled: boolean;
  scene?: boolean;
  legacy: boolean;
}) {
  const text = useLocaleText();
  return (
    <Field label={text("Foot contact", "足底接触")}>
      <select
        className={fieldClass}
        disabled={disabled}
        value={value}
        onChange={(event) => onChange(event.currentTarget.value as FraxContactMode | "")}
      >
        <option value="">{text("Auto (robot preset)", "自动（机器人预设）")}</option>
        {!legacy && <option value="support">{text("Support", "支撑约束")}</option>}
        {!legacy && !scene && (
          <option value="hierarchical">
            {text("Hierarchical (flat only)", "分层求解（仅平地）")}
          </option>
        )}
        <option value="off">{text("Off", "关闭")}</option>
      </select>
    </Field>
  );
}
