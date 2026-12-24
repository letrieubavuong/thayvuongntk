-- Chạy đoạn SQL này trong Supabase -> SQL Editor để tạo bảng lưu Đề thi, Phiên thi (theo dõi trực tiếp) và Bài làm

create table if not exists exams (
  code text primary key,
  title text not null,
  duration_minutes int not null default 45,
  show_explanation boolean not null default true,
  questions jsonb not null,
  created_at timestamptz not null default now()
);

create table if not exists exam_sessions (
  exam_code text not null references exams(code) on delete cascade,
  student_id text not null,
  student_name text not null,
  student_class text not null default '',
  status text not null default 'doing', -- 'doing' | 'submitted'
  answered_count int not null default 0,
  total_questions int not null default 0,
  score numeric(5,2),
  max_score numeric(5,2),
  started_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),
  primary key (exam_code, student_id)
);

create table if not exists submissions (
  id bigint generated always as identity primary key,
  exam_code text not null references exams(code) on delete cascade,
  student_id text not null default '',
  student_name text not null,
  student_class text not null default '',
  score numeric(5,2) not null,
  max_score numeric(5,2) not null,
  part1_score numeric(5,2) not null default 0,
  part2_score numeric(5,2) not null default 0,
  part3_score numeric(5,2) not null default 0,
  answers jsonb not null default '{}'::jsonb,
  submitted_at timestamptz not null default now()
);

create index if not exists idx_submissions_exam_code on submissions(exam_code);
create index if not exists idx_sessions_exam_code on exam_sessions(exam_code);

-- Đảm bảo bảng submissions có cột student_id nếu đã tạo từ phiên bản cũ
alter table submissions add column if not exists student_id text not null default '';

-- Cấp quyền đầy đủ cho service_role (tránh lỗi 403 permission denied)
grant usage on schema public to service_role;
grant all privileges on table exams, exam_sessions, submissions to service_role;
grant usage, select on all sequences in schema public to service_role;

-- Bổ sung cột theo dõi vi phạm & không thao tác & lưu nháp bài làm
alter table exam_sessions add column if not exists violation_count int not null default 0;
alter table exam_sessions add column if not exists idle_seconds int not null default 0;
alter table exam_sessions add column if not exists last_warning text not null default '';
alter table exam_sessions add column if not exists draft_answers jsonb not null default '{}'::jsonb;
alter table exams add column if not exists is_closed boolean not null default false;
alter table exams add column if not exists lock_until_all_done boolean not null default true;
alter table exams add column if not exists announcement text not null default '';
alter table exams add column if not exists shuffle_per_student boolean not null default false;
alter table exams add column if not exists allowed_students jsonb not null default '[]'::jsonb;
alter table exams add column if not exists mode text not null default 'exam'; -- 'exam' | 'homework' | 'game'
alter table exams add column if not exists assigned_at text not null default '';
alter table exams add column if not exists due_at text not null default '';
