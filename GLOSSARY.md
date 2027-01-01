# Travel Scout

Works on its own to find award flights that fit what you asked for, along with the travel needed to reach them, and reports Proposals. It never books anything or transfers points.

Terms shared with `award-search-mcp` (Award Seat, Loyalty Program, Points Limit, Mixed Cabin, Last Seen, Points Transfer) keep that project's definitions. Trip, Plan, Stop, Travel and Itinerary are Travel Tabby's words and aren't used here.

## Language

**Brief**:
The agreed, written description of what the agent is looking for, with the limits it must work within. The agent works only from an approved Brief. A Brief ends for good only when the Planner taps Booked or once "arrive by" (plus any Stretch) has passed.
_Avoid_: Request, search, query, trip

**Pause**:
What the Planner does to turn a running Brief off for a while without ending it. A paused Brief searches nothing, builds no Proposals, sends no emails and takes no share of the daily calls or the cash allowance. Its chat stays open, and "arrive by" passing still ends it.
_Avoid_: Stop (Pause's name before #87, and Travel Tabby's word for a place on a Plan), cancel, end

**Resume**:
Turning a paused Brief back on, with Resume or by approving a new version. Refused once "arrive by" has passed, or for a Cash Brief whose searches don't fit the daily cash allowance.
_Avoid_: Restart, unpause

**Cash Brief**:
A Brief for cash fares rather than award seats: one way, from an airport, a few airports or a whole city, to the same, for a set number of Travelers who all fly the same flights in one list of Acceptable Cabins. It may have a Cash Limit (optional) but has no Points Limit, Booking Groups, Reach or Positioning. A round trip is two Cash Briefs.
_Avoid_: Cash search, fare watch, cash alert

**Proposal**:
One result: an award flight plus the Positioning needed to reach it, shown with its points cost and cash cost side by side, or, for a Cash Brief, a cash fare. An award Proposal that costs both more points and more cash than another is dropped.
_Avoid_: Option, itinerary, match, plan

**Positioning**:
The travel and stays that connect the award flight to the journey: from where you'll be (Nice on July 17) to its departure airport, and from its arrival airport to where you need to end up (NYC to LAX). A Positioning flight booked separately from the award is labeled as a separate ticket. A Positioning flight that can be paid either way, with an award or a cash fare, gives one Proposal for each.
_Avoid_: Connection, bridge, transfer, feeder

**Points Limit**:
The most points you're willing to spend per seat, not for the whole booking, set separately for each cabin. Same per-seat meaning as in `award-search-mcp`.
_Avoid_: Budget, ceiling, max points total

**Cash Limit**:
The most cash you're willing to spend for all Travelers combined, covering award taxes and fees plus estimated Positioning, or in a Cash Brief, the fare. Unlike the Points Limit it can bend: going over it flags a Proposal rather than ruling it out. Required in an award Brief, optional in a Cash Brief.
_Avoid_: Budget, cash budget

**Stretch**:
How far a limit in a Brief may bend without asking you, set when the Brief is agreed. A Proposal that uses a Stretch is labeled as stretched. A limit with no Stretch stays fixed. Booking Groups and Acceptable Cabins never bend. On "arrive by", the Stretch is only days past that date; the days between leaving and arriving are the window itself, never a Stretch.
_Avoid_: Flex, tolerance, wiggle room

**Transfer Partner**:
A Loyalty Program that one of your card programs (Chase, Amex, Capital One) can move points into, at a set ratio. The agent only proposes seats in programs that are Transfer Partners.
_Avoid_: Airline partner, transfer option

**Reach**:
How far from the starting point, or from the destination, the award flight may begin or end. For example, "anywhere reachable from Nice by train in under 7 hours", or "any US hub with a same-day connection to LAX". The agent may try any airport within the Reach without asking.
_Avoid_: Radius, range

**Travelers**:
The people a Brief is finding flights for. All Travelers fly on the same flights, though not always in the same cabin.
_Avoid_: Passengers, party, group

**Booking Group**:
The Travelers who share one award booking and pay for it with their own points, usually a household. Each Booking Group says which card programs it holds, never its balances, and books and transfers points itself.
_Avoid_: Household, party, account

**Acceptable Cabins**:
The cabins a Booking Group (or everyone in a Cash Brief) will fly in, in order of preference, for example "premium economy, economy OK". A Booking Group is never offered a cabin it didn't list.
_Avoid_: Mixed cabin (that means one flight with a lower-cabin leg), cabin preference

**Planner**:
The one person who uses Travel Scout: writes and approves Briefs and forwards Proposals to the Booking Groups. The other Travelers never sign in. In Travel Tabby, the Planner is a Conductor who can open Scout's tab.
_Avoid_: Owner, user, organizer, Conductor (that's Travel Tabby's word)
