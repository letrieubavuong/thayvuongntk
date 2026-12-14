# Phòng Thi Online chuẩn `ex_test` (Vercel + Supabase)

Hệ thống thi trắc nghiệm online dành cho giáo viên soạn đề chuẩn LaTeX `ex_test` (hỗ trợ đủ 3 phần GDPT 2018: `\choice`, `\choiceTF`, `\shortans`, kèm `\loigiai` và hiển thị công thức toán KaTeX).

## 1. Chạy thử ngay trên máy (Local)
Chạy `start_local.bat` (hoặc `python run_local.py`):
- Trang Giáo viên: `http://127.0.0.1:8000/admin.html` (mật khẩu mặc định: `123456`)
- Trang Học sinh: `http://127.0.0.1:8000/`
- Khi chạy local chưa có Supabase, dữ liệu tự lưu vào `data/db.json`.

## 2. Đưa lên Internet miễn phí với Vercel + Supabase

### Bước 1: Tạo Database miễn phí trên Supabase
1. Đăng ký tài khoản tại [supabase.com](https://supabase.com) và tạo Project mới.
2. Vào **SQL Editor**, dán toàn bộ nội dung file `supabase_schema.sql` và bấm **Run**.
3. Vào **Project Settings → API**, copy 2 giá trị:
   - `Project URL` (`SUPABASE_URL`)
   - `service_role` secret key (`SUPABASE_KEY`)

### Bước 2: Deploy lên Vercel
1. Đẩy thư mục `vercel-exam-app` lên GitHub (hoặc import trực tiếp).
2. Vào [vercel.com](https://vercel.com) → **Add New Project** → chọn repo vừa tạo.
3. Trong phần **Environment Variables**, thêm 3 biến:
   - `SUPABASE_URL` = Project URL của Supabase
   - `SUPABASE_KEY` = `service_role` key của Supabase
   - `ADMIN_PASSWORD` = Mật khẩu giáo viên của bạn (ví dụ `matkhaucuatoi`)
4. Bấm **Deploy**! Sau ~1 phút bạn sẽ có link web thi online dạng `https://ten-du-an.vercel.app`.
