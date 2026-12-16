import { describe, expect, it } from "vitest";
import { defaultScopeKey, parseScope, tournamentsInScope, type Tournament } from "./scope";

const t = (key: string, label: string, gender: "male" | "female"): Tournament => {
  const [competitionId, seasonId] = key.split(":").map(Number);
  return { key, competitionId, seasonId, label, gender, matches: 64, firstMatchDate: "2022-11-20", lastMatchDate: "2022-12-18" };
};
const WC2018 = t("43:3", "FIFA World Cup 2018", "male");
const WC2022 = t("43:106", "FIFA World Cup 2022", "male");
const WWC2023 = t("72:107", "Women's World Cup 2023", "female");

describe("parseScope", () => {
  it("accepts a ready tournament", () => {
    expect(parseScope("43:106", [WC2018, WC2022])).toMatchObject({ kind: "tournament", key: "43:106", gender: "male" });
  });

  it("accepts an all-tournaments scope for a gender with ready tournaments", () => {
    expect(parseScope("all:male", [WC2018])).toMatchObject({ kind: "all", key: "all:male", label: "All men's tournaments" });
  });

  it.each([undefined, null, "", "43:999", "all", "all:mixed", "43:106; DROP TABLE x", 43])(
    "rejects %s", (value) => {
      expect(parseScope(value, [WC2018, WC2022])).toBeNull();
    },
  );

  it("rejects a gender with no ready tournaments", () => {
    expect(parseScope("all:female", [WC2018])).toBeNull();
  });
});

describe("tournamentsInScope", () => {
  it("never mixes genders", () => {
    const all = [WC2018, WC2022, WWC2023];
    expect(tournamentsInScope(parseScope("all:male", all)!, all)).toEqual([WC2018, WC2022]);
    expect(tournamentsInScope(parseScope("all:female", all)!, all)).toEqual([WWC2023]);
  });
});

describe("defaultScopeKey", () => {
  it("prefers men's, falls back to women's, and is null with nothing loaded", () => {
    expect(defaultScopeKey([WWC2023, WC2018])).toBe("all:male");
    expect(defaultScopeKey([WWC2023])).toBe("all:female");
    expect(defaultScopeKey([])).toBeNull();
  });
});
