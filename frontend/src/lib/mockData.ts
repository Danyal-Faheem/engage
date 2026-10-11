import type { CampusEvent, MyInvolvementData, Organization, PublicMember } from "../types";

/**
 * Initial mock student organizations.
 */
export const INITIAL_ORGANIZATIONS: Organization[] = [
  {
    id: "org-001",
    slug: "robotics-society",
    name: "Robotics & Autonomous Systems Society",
    tagline: "Designing next-gen humanoid robotics, rover hardware, and autonomous software.",
    description:
      "The premier collegiate robotics engineering community. We compete globally in NASA Rover Challenges, RoboCup, and host hands-on workshops in ROS2, embedded C++, and computer vision. Open to all students passionate about hardware, firmware, and AI.",
    category: "tech",
    logo_url:
      "https://images.unsplash.com/photo-1485827404703-89b55fcc595e?w=240&auto=format&fit=crop&q=80",
    cover_image_url:
      "https://images.unsplash.com/photo-1581092160607-ee22621dd758?w=1200&auto=format&fit=crop&q=80",
    contact_email: "robotics@campus.edu",
    website_url: "https://robotics.campus.edu",
    visibility: "listed",
    membership_policy: "open",
    member_count: 84,
    created_at: "2024-08-15T10:00:00Z",
  },
  {
    id: "org-002",
    slug: "solar-racing",
    name: "Solar Racing Team",
    tagline: "Engineering ultra-aerodynamic carbon-fiber solar vehicles for world challenges.",
    description:
      "Multidisciplinary student racing project building high-efficiency solar-powered electric vehicles. Pushing boundary materials, telemetry, battery management, and aerodynamic modeling across international tracks.",
    category: "tech",
    logo_url:
      "https://images.unsplash.com/photo-1558441719-f927b8245558?w=240&auto=format&fit=crop&q=80",
    cover_image_url:
      "https://images.unsplash.com/photo-1508974239320-0a029497e820?w=1200&auto=format&fit=crop&q=80",
    contact_email: "solar@campus.edu",
    website_url: "https://solarcar.campus.edu",
    visibility: "listed",
    membership_policy: "application",
    member_count: 52,
    created_at: "2024-09-01T12:00:00Z",
  },
  {
    id: "org-003",
    slug: "acm",
    name: "Association for Computing Machinery (ACM)",
    tagline: "Advancing computing as a science and a profession across campus.",
    description:
      "Host of annual campus Hackathons, algorithmic coding competitions, and industry guest lectures with leading AI and software architects. We provide mentorship, project incubator teams, and tech interview prep.",
    category: "academic",
    logo_url:
      "https://images.unsplash.com/photo-1517694712202-14dd9538aa97?w=240&auto=format&fit=crop&q=80",
    cover_image_url:
      "https://images.unsplash.com/photo-1526374965328-7f61d4dc18c5?w=1200&auto=format&fit=crop&q=80",
    contact_email: "acm@campus.edu",
    website_url: "https://acm.campus.edu",
    visibility: "listed",
    membership_policy: "open",
    member_count: 168,
    created_at: "2024-08-01T09:00:00Z",
  },
  {
    id: "org-004",
    slug: "culinary-guild",
    name: "Campus Culinary & Fermentation Guild",
    tagline: "Mastering gastronomy, artisan baking, and food science cultures.",
    description:
      "Weekly test-kitchen sessions, sourdough workshops, coffee cupping, and farm-to-table campus dinners. Celebrating sustainable regional food systems and kitchen chemistry.",
    category: "arts",
    logo_url:
      "https://images.unsplash.com/photo-1556910103-1c02745aae4d?w=240&auto=format&fit=crop&q=80",
    cover_image_url:
      "https://images.unsplash.com/photo-1507048293526-724bc275490a?w=1200&auto=format&fit=crop&q=80",
    contact_email: "culinary@campus.edu",
    website_url: "https://culinary.campus.edu",
    visibility: "listed",
    membership_policy: "open",
    member_count: 43,
    created_at: "2024-10-10T14:00:00Z",
  },
  {
    id: "org-005",
    slug: "debate-union",
    name: "Parliamentary Debate Union",
    tagline: "Rigorous argumentation, rhetoric, and international parliamentary tournaments.",
    description:
      "Representing campus in international debate circuits with weekly public policy drills, rhetoric sparring, and ethics discussions. Open to novices and experienced speakers alike.",
    category: "academic",
    logo_url:
      "https://images.unsplash.com/photo-1475721027785-f74eccf877e2?w=240&auto=format&fit=crop&q=80",
    cover_image_url:
      "https://images.unsplash.com/photo-1434030216411-0b793f4b4173?w=1200&auto=format&fit=crop&q=80",
    contact_email: "debate@campus.edu",
    website_url: "https://debate.campus.edu",
    visibility: "listed",
    membership_policy: "open",
    member_count: 36,
    created_at: "2024-08-20T11:00:00Z",
  },
  {
    id: "org-006",
    slug: "alpine-society",
    name: "Alpine & Wilderness Expedition Society",
    tagline: "Trail running, rock climbing, backcountry skiing, and conservation.",
    description:
      "Organizing weekend expeditions, wilderness first-aid training, gear rentals, and trail maintenance volunteering. Fostering environmental stewardship and wilderness exploration.",
    category: "sports",
    logo_url:
      "https://images.unsplash.com/photo-1464822759023-fed622ff2c3b?w=240&auto=format&fit=crop&q=80",
    cover_image_url:
      "https://images.unsplash.com/photo-1519681393784-d120267933ba?w=1200&auto=format&fit=crop&q=80",
    contact_email: "alpine@campus.edu",
    website_url: "https://alpine.campus.edu",
    visibility: "listed",
    membership_policy: "open",
    member_count: 112,
    created_at: "2024-09-12T16:00:00Z",
  },
];

/**
 * Public roster members per organization slug.
 */
export const MOCK_ROSTERS: Record<string, PublicMember[]> = {
  "robotics-society": [
    {
      id: "mem-01",
      user_id: "persona-officer-002",
      display_name: "Alex Chen",
      role: "officer",
      officer_title: "President & Systems Architect",
      created_at: "2024-08-15T10:00:00Z",
    },
    {
      id: "mem-02",
      user_id: "user-sophia",
      display_name: "Sophia Taylor",
      role: "officer",
      officer_title: "Hardware Lead",
      created_at: "2024-08-16T11:00:00Z",
    },
    {
      id: "mem-03",
      user_id: "user-marcus",
      display_name: "Marcus Vance",
      role: "officer",
      officer_title: "Software Lead",
      created_at: "2024-08-20T09:00:00Z",
    },
    {
      id: "mem-04",
      user_id: "persona-student-001",
      display_name: "Jane Doe",
      role: "member",
      created_at: "2024-09-05T14:30:00Z",
    },
    {
      id: "mem-05",
      user_id: "user-liam",
      display_name: "Liam O'Connor",
      role: "member",
      created_at: "2024-09-10T12:00:00Z",
    },
  ],
  "solar-racing": [
    {
      id: "mem-10",
      user_id: "user-elena",
      display_name: "Elena Rostova",
      role: "officer",
      officer_title: "Team Captain",
      created_at: "2024-09-01T12:00:00Z",
    },
    {
      id: "mem-11",
      user_id: "user-tariq",
      display_name: "Tariq Mansoor",
      role: "officer",
      officer_title: "Aerodynamics Director",
      created_at: "2024-09-02T13:00:00Z",
    },
  ],
  acm: [
    {
      id: "mem-20",
      user_id: "user-maya",
      display_name: "Maya Lin",
      role: "officer",
      officer_title: "Chapter Chair",
      created_at: "2024-08-01T09:00:00Z",
    },
    {
      id: "mem-21",
      user_id: "user-devon",
      display_name: "Devon Brooks",
      role: "officer",
      officer_title: "Vice Chair & Hackathon Lead",
      created_at: "2024-08-05T10:00:00Z",
    },
  ],
};

/**
 * Initial campus events list.
 */
const mockRoverEvent: CampusEvent = {
  id: "evt-001",
  organization: {
    id: "org-001",
    slug: "robotics-society",
    name: "Robotics & Autonomous Systems Society",
    category: "tech",
    logo_url:
      "https://images.unsplash.com/photo-1485827404703-89b55fcc595e?w=240&auto=format&fit=crop&q=80",
  },
  title: "Autonomous Rover Hardware Showcase & Live Demo",
  description:
    "Witness our competition rover traverse simulated planetary obstacles live! Includes hands-on teardown of the custom rocker-bogie suspension, motor controller telemetry, and LiDAR SLAM visualization.",
  category: "workshop",
  status: "published",
  audience: "campus",
  starts_at: new Date(Date.now() + 24 * 3600 * 1000).toISOString(),
  ends_at: new Date(Date.now() + 27 * 3600 * 1000).toISOString(),
  timezone: "America/New_York",
  location: "Engineering Hall Maker Lab 204",
  capacity: 60,
  active_registrations_count: 38,
  is_registered: true,
  checkin_pin: "4829",
  created_at: "2025-01-10T12:00:00Z",
};

export const INITIAL_EVENTS: CampusEvent[] = [
  mockRoverEvent,
  {
    id: "evt-002",
    organization: {
      id: "org-003",
      slug: "acm",
      name: "Association for Computing Machinery (ACM)",
      category: "academic",
      logo_url:
        "https://images.unsplash.com/photo-1517694712202-14dd9538aa97?w=240&auto=format&fit=crop&q=80",
    },
    title: "Spring Hackathon 2026: Agentic Systems in Production",
    description:
      "A 36-hour weekend sprint building practical agentic developer tooling and resilient campus workflows. Mentors from top AI labs, high-bandwidth compute credits, and $5,000 in prizes.",
    category: "competition",
    status: "published",
    audience: "campus",
    starts_at: new Date(Date.now() + 4 * 24 * 3600 * 1000).toISOString(),
    ends_at: new Date(Date.now() + 6 * 24 * 3600 * 1000).toISOString(),
    timezone: "America/New_York",
    location: "Innovation Hub Concourse & Virtual",
    capacity: 150,
    active_registrations_count: 114,
    is_registered: false,
    checkin_pin: "7712",
    created_at: "2025-01-12T15:00:00Z",
  },
  {
    id: "evt-003",
    organization: {
      id: "org-002",
      slug: "solar-racing",
      name: "Solar Racing Team",
      category: "tech",
      logo_url:
        "https://images.unsplash.com/photo-1558441719-f927b8245558?w=240&auto=format&fit=crop&q=80",
    },
    title: "Carbon Fiber Aerodynamics & Wind Tunnel Testing",
    description:
      "Deep dive into computational fluid dynamics (CFD) correlation versus physical boundary layer smoke visualization inside our subsonic wind tunnel facility.",
    category: "workshop",
    status: "published",
    audience: "campus",
    starts_at: new Date(Date.now() + 2 * 24 * 3600 * 1000).toISOString(),
    ends_at: new Date(Date.now() + 2 * 24 * 3600 * 1000 + 3 * 3600 * 1000).toISOString(),
    timezone: "America/New_York",
    location: "Fluid Dynamics Lab B12",
    capacity: 25,
    active_registrations_count: 21,
    is_registered: false,
    checkin_pin: "3914",
    created_at: "2025-01-14T09:00:00Z",
  },
  {
    id: "evt-004",
    organization: {
      id: "org-004",
      slug: "culinary-guild",
      name: "Campus Culinary & Fermentation Guild",
      category: "arts",
      logo_url:
        "https://images.unsplash.com/photo-1556910103-1c02745aae4d?w=240&auto=format&fit=crop&q=80",
    },
    title: "Artisan Sourdough Microbiology & Blind Tasting",
    description:
      "Explore wild yeast strains, lactic acid fermentation curves, and hydration techniques. Every attendee takes home a 15-year-old active starter culture.",
    category: "social",
    status: "published",
    audience: "campus",
    starts_at: new Date(Date.now() + 7 * 24 * 3600 * 1000).toISOString(),
    ends_at: new Date(Date.now() + 7 * 24 * 3600 * 1000 + 2 * 3600 * 1000).toISOString(),
    timezone: "America/New_York",
    location: "Student Center Culinary Studio",
    capacity: 30,
    active_registrations_count: 29,
    is_registered: false,
    checkin_pin: "6251",
    created_at: "2025-01-15T11:30:00Z",
  },
];

const mockDebateEvent: CampusEvent = {
  id: "evt-005",
  organization: {
    id: "org-005",
    slug: "debate-union",
    name: "Parliamentary Debate Union",
    category: "academic",
    logo_url:
      "https://images.unsplash.com/photo-1475721027785-f74eccf877e2?w=240&auto=format&fit=crop&q=80",
  },
  title: "Intercollegiate Exhibition: Ethics of Artificial Cognition",
  description:
    "Past parliamentary exhibition debate between Oxford and campus delegates debating whether autonomous synthetic entities warrant legal personhood.",
  category: "speaker",
  status: "published",
  audience: "campus",
  starts_at: new Date(Date.now() - 3 * 24 * 3600 * 1000).toISOString(),
  ends_at: new Date(Date.now() - 3 * 24 * 3600 * 1000 + 2 * 3600 * 1000).toISOString(),
  timezone: "America/New_York",
  location: "Memorial Hall Auditorium",
  capacity: 200,
  active_registrations_count: 142,
  is_registered: true,
  checkin_pin: "8490",
  created_at: "2024-12-20T10:00:00Z",
};

INITIAL_EVENTS.push(mockDebateEvent);

/**
 * Initial personal involvement timeline data.
 */
export const INITIAL_INVOLVEMENT: MyInvolvementData = {
  memberships: [
    {
      id: "mem-04",
      organization: {
        id: "org-001",
        slug: "robotics-society",
        name: "Robotics & Autonomous Systems Society",
        category: "tech",
        logo_url:
          "https://images.unsplash.com/photo-1485827404703-89b55fcc595e?w=240&auto=format&fit=crop&q=80",
      },
      user: {
        id: "persona-student-001",
        email: "jane.doe@campus.edu",
        display_name: "Jane Doe",
        is_staff: false,
        date_joined: "2024-09-01T08:00:00Z",
      },
      role: "member",
      state: "active",
      created_at: "2024-09-05T14:30:00Z",
    },
    {
      id: "mem-25",
      organization: {
        id: "org-003",
        slug: "acm",
        name: "Association for Computing Machinery (ACM)",
        category: "academic",
        logo_url:
          "https://images.unsplash.com/photo-1517694712202-14dd9538aa97?w=240&auto=format&fit=crop&q=80",
      },
      user: {
        id: "persona-student-001",
        email: "jane.doe@campus.edu",
        display_name: "Jane Doe",
        is_staff: false,
        date_joined: "2024-09-01T08:00:00Z",
      },
      role: "member",
      state: "active",
      created_at: "2024-09-12T10:00:00Z",
    },
  ],
  registrations: [
    {
      id: "reg-01",
      event: mockRoverEvent,
      user: {
        id: "persona-student-001",
        email: "jane.doe@campus.edu",
        display_name: "Jane Doe",
        is_staff: false,
        date_joined: "2024-09-01T08:00:00Z",
      },
      status: "registered",
      registered_at: "2025-01-11T14:20:00Z",
    },
    {
      id: "reg-05",
      event: mockDebateEvent,
      user: {
        id: "persona-student-001",
        email: "jane.doe@campus.edu",
        display_name: "Jane Doe",
        is_staff: false,
        date_joined: "2024-09-01T08:00:00Z",
      },
      status: "registered",
      registered_at: "2025-01-05T09:15:00Z",
    },
  ],
  attendances: [
    {
      id: "att-05",
      registration: {
        id: "reg-05",
        event: mockDebateEvent,
        user: {
          id: "persona-student-001",
          email: "jane.doe@campus.edu",
          display_name: "Jane Doe",
          is_staff: false,
          date_joined: "2024-09-01T08:00:00Z",
        },
        status: "registered",
        registered_at: "2025-01-05T09:15:00Z",
      },
      checked_in_at: new Date(Date.now() - 3 * 24 * 3600 * 1000 + 30 * 60 * 1000).toISOString(),
      checked_in_by: {
        id: "persona-officer-002",
        email: "alex.chen@campus.edu",
        display_name: "Alex Chen",
        is_staff: false,
        date_joined: "2024-08-01T00:00:00Z",
      },
      is_voided: false,
      created_at: new Date(Date.now() - 3 * 24 * 3600 * 1000 + 30 * 60 * 1000).toISOString(),
    },
  ],
};
