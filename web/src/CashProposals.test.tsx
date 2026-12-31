// Made-up fares only: the repo is public.
import { afterEach, describe, expect, it } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { CashDay, CashProposal, DayView, Thread } from "./api";
import { CashProposals } from "./CashProposals";
import { ProposalsTab } from "./ThreadPage";

afterEach(() => {
  cleanup();
  window.history.replaceState(null, "", "/");
});

function fare(overrides: Partial<CashProposal>): CashProposal {
  return {
    proposal_id: "p",
    on: "2027-05-04",
    cabin: "economy",
    cabin_matches: true,
    price: "900",
    per_person: "300.00",
    currency: "USD",
    over_cash_limit: false,
    stops: 0,
    duration_minutes: 300,
    departs_at: "2027-05-04T09:00:00",
    arrives_at: "2027-05-04T14:00:00",
    segments: [
      {
        airline: "ZZ",
        flight_number: "100",
        origin: "AAA",
        destination: "BBB",
        departs_at: "2027-05-04T09:00:00",
        arrives_at: "2027-05-04T14:00:00",
        cabin: "economy",
      },
    ],
    price_level: "typical",
    search_url: "https://flights.example/search?eco",
    seen_at: "2027-05-02T10:00:00+00:00",
    lowest_seen: null,
    as_of: null,
    ...overrides,
  };
}

const twoCabins: CashDay[] = [
  {
    day: "2027-05-04",
    cabins: [
      {
        cabin: "economy",
        proposals: [
          fare({
            proposal_id: "eco-stale",
            price: "2700",
            per_person: "900.00",
            over_cash_limit: true,
            as_of: "2027-05-02",
            price_level: "high",
            lowest_seen: { price: "2400", currency: "USD", on: "2027-04-28" },
          }),
          fare({
            proposal_id: "eco-one-stop",
            price: "3000",
            per_person: "1000.00",
            stops: 1,
            departs_at: "2027-05-04T22:30:00",
            arrives_at: "2027-05-05T08:15:00",
            segments: [
              {
                airline: "ZZ",
                flight_number: "7",
                origin: "AAA",
                destination: "CCC",
                departs_at: "2027-05-04T22:30:00",
                arrives_at: "2027-05-05T03:00:00",
                cabin: "economy",
              },
              {
                airline: "YY",
                flight_number: "42",
                origin: "CCC",
                destination: "BBB",
                departs_at: "2027-05-05T05:00:00",
                arrives_at: "2027-05-05T08:15:00",
                cabin: "economy",
              },
            ],
            as_of: null,
          }),
        ],
      },
      {
        cabin: "premium economy",
        proposals: [
          fare({
            proposal_id: "pe-pick",
            cabin: "premium economy",
            price: "2100",
            per_person: "700.00",
            price_level: "low",
            search_url: "https://flights.example/search?pe",
            as_of: null,
          }),
        ],
      },
    ],
  },
  {
    day: "2027-05-05",
    cabins: [{ cabin: "economy", proposals: [fare({ proposal_id: "next-day", on: "2027-05-05", as_of: null })] }],
  },
];

describe("a Cash Brief's Proposals", () => {
  it("shows each cabin's fares for the day with party price, per person, stops, times and airline", () => {
    render(<CashProposals days={twoCabins} pick={null} />);

    const eco = screen.getByRole("region", { name: "economy" });
    const [stale, oneStop] = within(eco).getAllByRole("listitem");
    expect(stale.textContent).toContain("$2,700");
    expect(stale.textContent).toContain("$900/person");
    expect(stale.textContent).toContain("nonstop");
    expect(stale.textContent).toContain("09:00 – 14:00");
    expect(stale.textContent).toContain("ZZ 100");
    expect(oneStop.textContent).toContain("1 stop via CCC");
    expect(oneStop.textContent).toContain("22:30 – 08:15 +1");
    expect(oneStop.textContent).toContain("ZZ 7, YY 42");

    const pe = screen.getByRole("region", { name: "premium economy" });
    expect(within(pe).getByRole("listitem").textContent).toContain("$2,100");
  });

  it("flags price level, lowest seen, the Cash Limit and a stale result", () => {
    render(<CashProposals days={twoCabins} pick={null} />);

    const [stale, fresh] = within(screen.getByRole("region", { name: "economy" })).getAllByRole("listitem");
    expect(stale.textContent).toContain("High price");
    expect(stale.textContent).toContain("lowest seen $2,400 on Apr 28");
    expect(stale.textContent).toContain("over Cash Limit");
    expect(stale.textContent).toContain("as of May 2");
    expect(fresh.textContent).not.toContain("as of");
    expect(fresh.textContent).not.toContain("over Cash Limit");
  });

  it("links each fare to its Google Flights search in a new tab, and books nothing", () => {
    render(<CashProposals days={twoCabins} pick={null} />);

    const pe = screen.getByRole("region", { name: "premium economy" });
    const link = within(pe).getByRole("link", { name: "Search on Google Flights" });
    expect(link.getAttribute("href")).toBe("https://flights.example/search?pe");
    expect(link.getAttribute("target")).toBe("_blank");
    expect(screen.queryByRole("button", { name: /book/i })).toBeNull();
  });

  it("shows the Cheapest pick above the list, saying its cabin when it isn't the first choice", () => {
    render(<CashProposals days={twoCabins} pick={{ proposal_id: "pe-pick", cabin: "premium economy" }} />);

    const pick = screen.getByRole("region", { name: "Cheapest" });
    expect(pick.textContent).toContain("$2,100");
    expect(pick.textContent).toContain("$700/person");
    expect(pick.textContent).toContain("Tue, May 4");
    expect(pick.textContent).toContain("premium economy");
    expect(within(pick).getByRole("link", { name: "Search on Google Flights" }).getAttribute("href")).toBe(
      "https://flights.example/search?pe",
    );
    expect(pick.textContent).not.toMatch(/fewest points|least cash/i);
  });

  it("shows another day's fares from its chip", () => {
    render(<CashProposals days={twoCabins} pick={null} />);

    fireEvent.click(screen.getByRole("tab", { name: /Wed, May 5/ }));

    const eco = screen.getByRole("region", { name: "economy" });
    expect(within(eco).getAllByRole("listitem")).toHaveLength(1);
    expect(screen.queryByRole("region", { name: "premium economy" })).toBeNull();
  });
});

const awardDays: DayView[] = [
  {
    day: "2027-07-17",
    hubs: [
      {
        city: "Hubtown",
        airports: ["HUB"],
        home: true,
        from_city: "Hubtown",
        getting_there: [],
        cost_per_person: null,
        best: [{ cabin: "business", points_per_seat: 60000 }],
        new_lines: 0,
        lines: [],
      },
    ],
  },
];

function thread(overrides: Partial<Thread>): Thread {
  return {
    thread_id: "t1",
    title: "A trip",
    status: "running",
    messages: [],
    approved_version: 1,
    pending_version: null,
    calls_a_day: 10,
    calls_used_today: 0,
    ended_because: null,
    last_build_short: false,
    proposals: [],
    days: [],
    picks: { picks: [], trade: null },
    cash_days: [],
    cash_pick: null,
    ...overrides,
  };
}

describe("the Proposals tab", () => {
  it("shows an award Brief's days by hub, with no cash view", () => {
    render(<ProposalsTab thread={thread({ days: awardDays })} onCallsUsed={() => {}} />);

    expect(screen.getByRole("button", { name: /Hubtown/ })).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Cheapest" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Search on Google Flights" })).toBeNull();
  });

  it("says when the last build couldn't check every price", () => {
    render(
      <ProposalsTab thread={thread({ days: awardDays, last_build_short: true })} onCallsUsed={() => {}} />,
    );

    expect(
      screen.getByText("The last build couldn't check every price, so this list may change on the next one."),
    ).toBeTruthy();
  });

  it("says nothing about the last build when it checked everything", () => {
    render(<ProposalsTab thread={thread({ days: awardDays })} onCallsUsed={() => {}} />);

    expect(screen.queryByText(/The last build couldn't check every price/)).toBeNull();
  });

  it("shows a Cash Brief's fares", () => {
    render(
      <ProposalsTab
        thread={thread({ cash_days: twoCabins, cash_pick: { proposal_id: "pe-pick", cabin: "premium economy" } })}
        onCallsUsed={() => {}}
      />,
    );

    expect(screen.getByRole("region", { name: "Cheapest" })).toBeTruthy();
    expect(screen.getByRole("region", { name: "economy" })).toBeTruthy();
  });
});
