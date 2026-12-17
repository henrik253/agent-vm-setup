import { tokens } from "../format";

const WIDTH = 4;
const GAP = 2;
const HEIGHT = 22;

/** Tokens per five minutes over the last hour. The newest bar is the dark one. */
export function Spark({ values }: { values: number[] }) {
  const highest = Math.max(...values, 1);
  const total = values.reduce((sum, value) => sum + value, 0);
  return (
    <svg
      className="spark"
      role="img"
      aria-label={`${tokens(total)} tokens in the last hour, in steps of five minutes`}
      width={values.length * (WIDTH + GAP) - GAP}
      height={HEIGHT}
    >
      {values.map((value, index) => {
        const height = value > 0 ? Math.max(2, Math.round((value / highest) * HEIGHT)) : 1;
        const last = index === values.length - 1;
        return (
          <rect
            key={index}
            className={value > 0 ? (last ? "spark__now" : "spark__bar") : "spark__none"}
            x={index * (WIDTH + GAP)}
            y={HEIGHT - height}
            width={WIDTH}
            height={height}
            rx={value > 0 ? 1 : 0}
          />
        );
      })}
    </svg>
  );
}
