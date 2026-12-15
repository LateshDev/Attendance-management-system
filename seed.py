"""
Database Seed Script
Populates the database with roles, admin/HOD accounts, official timetable teachers ONLY,
B.Tech CSE 3rd Year V(C) batch, official subjects, Monday-Saturday timetable,
15 random students in COM format (COM-001 to COM-015), and sample attendance.
"""
import random
from datetime import date, time, timedelta
from app.models import (
    db, Role, User, Batch, Subject, BatchSubject, Student, BatchStudent,
    AttendanceSession, AttendanceRecord, LeaveRequest, Setting, AuditLog,
    TimetableVersion, Timetable, AttendanceUnlock, CorrectionRequest
)


def _delete_user_safely(user_obj, fallback_admin_id):
    """Detach all foreign-key references before deleting a legacy user."""
    Batch.query.filter_by(teacher_id=user_obj.id).update({'teacher_id': None})
    BatchSubject.query.filter_by(teacher_id=user_obj.id).update({'teacher_id': None})
    Timetable.query.filter_by(teacher_id=user_obj.id).update({'teacher_id': None})
    Student.query.filter_by(user_id=user_obj.id).update({'user_id': None})
    AttendanceSession.query.filter_by(marked_by_id=user_obj.id).update({'marked_by_id': fallback_admin_id})
    AttendanceUnlock.query.filter_by(unlocked_by_id=user_obj.id).update({'unlocked_by_id': fallback_admin_id})
    CorrectionRequest.query.filter_by(teacher_id=user_obj.id).update({'teacher_id': None})
    LeaveRequest.query.filter_by(reviewed_by_id=user_obj.id).update({'reviewed_by_id': None})
    AuditLog.query.filter_by(user_id=user_obj.id).update({'user_id': None})
    db.session.delete(user_obj)


def seed(target_app=None):
    def run_seed():
        from app.models import auto_migrate_schema
        auto_migrate_schema()

        try:
            if (
                Setting.get_value('seed_v3_com15_timetable') == 'done'
                and Batch.query.filter_by(batch_code='BTECH-CSE-3C', status='Active').first()
                and Student.query.filter_by(status='Active').count() >= 15
            ):
                print("Database already synced with timetable teachers and 15 COM students.", flush=True)
                return
        except Exception:
            db.session.rollback()

        print("Ensuring all database tables exist...", flush=True)
        db.create_all()

        # -------------------------------------------------------------
        # 1. ROLES (ADMIN, HOD, TEACHER, STUDENT)
        # -------------------------------------------------------------
        roles_data = [
            ('ADMIN', 'Full system administrator with unrestricted privileges'),
            ('HOD', 'Head of Department with attendance correction authorization and academic oversight'),
            ('TEACHER', 'Academic faculty member with timetable lecture marking access'),
            ('STUDENT', 'Student account with access to attendance records, correction disputes, and leave requests')
        ]
        roles_map = {}
        for rname, rdesc in roles_data:
            role = Role.query.filter_by(name=rname).first()
            if not role:
                role = Role(name=rname, description=rdesc)
                db.session.add(role)
                db.session.flush()
            roles_map[rname] = role

        db.session.commit()

        # -------------------------------------------------------------
        # 2. SETTINGS (Faculty of Technology and Computer Applications)
        # -------------------------------------------------------------
        Setting.set_value('institution_name', 'Faculty of Technology and Computer Applications', 'Institution Name')
        Setting.set_value('academic_session', '2026–27', 'Active Academic Session')
        Setting.set_value('contact_email', 'admin@example.com', 'Admin Contact')
        Setting.set_value('low_attendance_threshold', '75.0', 'Defaulter Warning Threshold Percentage')

        # -------------------------------------------------------------
        # 3. USERS (Admin & HOD)
        # -------------------------------------------------------------
        admin_user = User.query.filter_by(email='admin@example.com').first()
        if not admin_user:
            admin_user = User(
                email='admin@example.com',
                username='admin',
                full_name='System Administrator',
                phone='+91 9876500001',
                role_id=roles_map['ADMIN'].id,
                is_active=True
            )
            admin_user.set_password('Admin@12345')
            db.session.add(admin_user)

        hod_user = User.query.filter_by(email='hod.cse@example.com').first()
        if not hod_user:
            hod_user = User(
                email='hod.cse@example.com',
                username='hod_cse',
                full_name='Dr. Alok Verma',
                phone='+91 9876500002',
                role_id=roles_map['HOD'].id,
                is_active=True
            )
            hod_user.set_password('Hod@12345')
            db.session.add(hod_user)

        db.session.commit()

        # -------------------------------------------------------------
        # 4. TIMETABLE TEACHERS ONLY (Exact 7 Faculty from Timetable)
        # -------------------------------------------------------------
        teachers_data = [
            ("HBT", "Harish Bhatt Tripathi", "hbt@example.com"),
            ("RPL", "Rahul Prakash Lal", "rpl@example.com"),
            ("PMA", "Priya Mehta Arora", "pma@example.com"),
            ("SBT", "Sneha Bansal Tyagi", "sbt@example.com"),
            ("DPR", "Deepak Pratap Rawat", "dpr@example.com"),
            ("AJM", "Anjali Joshi Mehta", "ajm@example.com"),
            ("PM", "Pankaj Mishra", "pm@example.com")
        ]

        allowed_teacher_emails = {email for _, _, email in teachers_data}

        # Remove any teacher accounts not present in the official timetable
        extra_teachers = User.query.join(Role).filter(Role.name == 'TEACHER').all()
        for extra_t in extra_teachers:
            if extra_t.email.lower() not in allowed_teacher_emails:
                _delete_user_safely(extra_t, admin_user.id)
        db.session.commit()

        teacher_map = {}
        for initials, name, email in teachers_data:
            t_user = User.query.filter_by(email=email).first()
            if not t_user:
                t_user = User(
                    email=email,
                    username=initials.lower(),
                    full_name=name,
                    phone='+91 9811122233',
                    initials=initials,
                    role_id=roles_map['TEACHER'].id,
                    is_active=True
                )
                t_user.set_password('Teacher@12345')
                db.session.add(t_user)
                db.session.flush()
            else:
                t_user.initials = initials
                t_user.full_name = name
                t_user.username = initials.lower()
                t_user.role_id = roles_map['TEACHER'].id
                t_user.is_active = True
            teacher_map[initials] = t_user

        db.session.commit()

        # -------------------------------------------------------------
        # 5. BATCH: B.Tech CSE 3rd Year V(C)
        # -------------------------------------------------------------
        batch_vc = Batch.query.filter_by(batch_code='BTECH-CSE-3C').first()
        if not batch_vc:
            batch_vc = Batch(
                batch_name='B.Tech CSE 3rd Year V(C)',
                batch_code='BTECH-CSE-3C',
                course_name='B.Tech (Computer Science & Engineering)',
                teacher_id=teacher_map['HBT'].id,
                start_date=date(2026, 9, 12),
                status='Active'
            )
            db.session.add(batch_vc)
            db.session.flush()
        else:
            batch_vc.status = 'Active'
            batch_vc.teacher_id = teacher_map['HBT'].id

        # -------------------------------------------------------------
        # 6. SUBJECTS (Official Timetable Curriculum)
        # -------------------------------------------------------------
        subjects_data = [
            ("Fundamentals of TQM", "TQM", "HBT"),
            ("Computer Networks", "CN", "RPL"),
            ("Operating System", "OS", "PMA"),
            ("Software Engineering and QA", "S/W QA", "SBT"),
            ("Data Analysis Using Spreadsheet LAB", "Spreadsheet Lab", "DPR"),
            ("Machine Learning", "ML", "AJM"),
            ("Operating System Lab", "OS Lab", "PMA"),
            ("Computer Networks Lab", "CN Lab", "RPL"),
            ("Practice Lab / Library", "Practice Lab", "PM"),
            ("Computer Networks Tutorial", "CN Tutorial", "RPL"),
            ("Operating System Tutorial", "OS Tutorial", "PMA"),
            ("Software Engineering and QA Tutorial", "S/W QA Tutorial", "SBT")
        ]

        allowed_subject_codes = {scode for _, scode, _ in subjects_data}

        # Clean up unused legacy non-timetable subjects (e.g. ACC-101, BST-102, etc.)
        for legacy_sub in Subject.query.all():
            if legacy_sub.subject_code not in allowed_subject_codes:
                has_sessions = AttendanceSession.query.filter_by(subject_id=legacy_sub.id).first() is not None
                has_tt = Timetable.query.filter_by(subject_id=legacy_sub.id).first() is not None
                if not has_sessions and not has_tt:
                    BatchSubject.query.filter_by(subject_id=legacy_sub.id).delete()
                    AttendanceUnlock.query.filter_by(subject_id=legacy_sub.id).delete()
                    db.session.delete(legacy_sub)
                else:
                    legacy_sub.status = 'Inactive'
        db.session.commit()

        subject_map = {}
        for sname, scode, t_init in subjects_data:
            subj = Subject.query.filter_by(subject_code=scode).first()
            if not subj:
                subj = Subject(
                    subject_name=sname,
                    subject_code=scode,
                    description=f"{sname} ({scode}) for B.Tech CSE 3rd Year",
                    status='Active'
                )
                db.session.add(subj)
                db.session.flush()
            else:
                subj.status = 'Active'
                subj.subject_name = sname
            subject_map[scode] = subj

            # Link subject & exact timetable teacher to batch
            t_usr = teacher_map.get(t_init)
            bs = BatchSubject.query.filter_by(batch_id=batch_vc.id, subject_id=subj.id).first()
            if not bs:
                bs = BatchSubject(
                    batch_id=batch_vc.id,
                    subject_id=subj.id,
                    teacher_id=t_usr.id if t_usr else None
                )
                db.session.add(bs)
            else:
                bs.teacher_id = t_usr.id if t_usr else None

        db.session.commit()

        # -------------------------------------------------------------
        # 7. OFFICIAL WEEKLY TIMETABLE
        # -------------------------------------------------------------
        tt_version = TimetableVersion.query.filter_by(batch_id=batch_vc.id).first()
        if not tt_version:
            tt_version = TimetableVersion(
                batch_id=batch_vc.id,
                version_name="Official Timetable 2026-27",
                effective_from=date(2026, 9, 12),
                is_active=True
            )
            db.session.add(tt_version)
            db.session.flush()
        else:
            tt_version.is_active = True

        p_times = {
            1: (time(9, 0), time(10, 0)),
            2: (time(10, 0), time(11, 0)),
            3: (time(11, 20), time(12, 20)),
            4: (time(12, 20), time(13, 20)),
            5: (time(14, 0), time(15, 0))
        }

        weekly_schedule = {
            "Monday": [
                (1, "TQM", "HBT", "Theory"),
                (2, "CN", "RPL", "Theory"),
                (3, "OS", "PMA", "Theory"),
                (4, "S/W QA", "SBT", "Theory"),
                (5, "Practice Lab", "PM", "Practical")
            ],
            "Tuesday": [
                (1, "CN", "RPL", "Theory"),
                (2, "Spreadsheet Lab", "DPR", "Practical"),
                (3, "S/W QA", "SBT", "Theory"),
                (4, "OS", "PMA", "Theory"),
                (5, "S/W QA Tutorial", "SBT", "Tutorial")
            ],
            "Wednesday": [
                (1, "OS Lab", "PMA", "Practical"),
                (2, "OS Lab", "PMA", "Practical"),
                (3, "TQM", "HBT", "Theory"),
                (4, "ML", "AJM", "Theory"),
                (5, "CN Tutorial", "RPL", "Tutorial")
            ],
            "Thursday": [
                (1, "ML", "AJM", "Theory"),
                (2, "OS", "PMA", "Theory"),
                (3, "CN Lab", "RPL", "Practical"),
                (4, "CN Lab", "RPL", "Practical"),
                (5, "Spreadsheet Lab", "DPR", "Practical")
            ],
            "Friday": [
                (1, "TQM", "HBT", "Theory"),
                (2, "ML", "AJM", "Theory"),
                (3, "S/W QA", "SBT", "Theory"),
                (4, "Practice Lab", "PM", "Practical"),
                (5, "OS Tutorial", "PMA", "Tutorial")
            ],
            "Saturday": [
                (1, "ML", "AJM", "Theory"),
                (2, "CN", "RPL", "Theory"),
                (3, "Spreadsheet Lab", "DPR", "Practical"),
                (4, "Spreadsheet Lab", "DPR", "Practical"),
                (5, None, None, "Free")
            ]
        }

        for day, slots in weekly_schedule.items():
            for p_num, s_code, t_init, p_type in slots:
                st_t, et_t = p_times[p_num]
                sub = subject_map.get(s_code)
                t_usr = teacher_map.get(t_init)
                existing_slot = Timetable.query.filter_by(
                    version_id=tt_version.id,
                    day_of_week=day,
                    period_number=p_num
                ).first()
                if not existing_slot:
                    slot = Timetable(
                        version_id=tt_version.id,
                        batch_id=batch_vc.id,
                        day_of_week=day,
                        period_number=p_num,
                        start_time=st_t,
                        end_time=et_t,
                        subject_id=sub.id if sub else None,
                        teacher_id=t_usr.id if t_usr else None,
                        room_number="5208",
                        period_type=p_type
                    )
                    db.session.add(slot)
                else:
                    existing_slot.batch_id = batch_vc.id
                    existing_slot.start_time = st_t
                    existing_slot.end_time = et_t
                    existing_slot.subject_id = sub.id if sub else None
                    existing_slot.teacher_id = t_usr.id if t_usr else None
                    existing_slot.period_type = p_type

        db.session.commit()

        # -------------------------------------------------------------
        # 8. 15 RANDOM STUDENTS IN COM FORMAT (COM-001 TO COM-015)
        # -------------------------------------------------------------
        students_data = [
            ("COM-001", "Rahul Sharma", "rahul.s@example.com", "+91 9811001101"),
            ("COM-002", "Aman Gupta", "aman.g@example.com", "+91 9811001102"),
            ("COM-003", "Priya Patel", "priya.p@example.com", "+91 9811001103"),
            ("COM-004", "Neha Kapoor", "neha.k@example.com", "+91 9811001104"),
            ("COM-005", "Vikram Singh", "vikram.s@example.com", "+91 9811001105"),
            ("COM-006", "Aditya Joshi", "aditya.j@example.com", "+91 9811001106"),
            ("COM-007", "Rohan Mehta", "rohan.m@example.com", "+91 9811001107"),
            ("COM-008", "Anjali Nair", "anjali.n@example.com", "+91 9811001108"),
            ("COM-009", "Deepak Verma", "deepak.v@example.com", "+91 9811001109"),
            ("COM-010", "Kavita Rao", "kavita.r@example.com", "+91 9811001110"),
            ("COM-011", "Manish Reddy", "manish.r@example.com", "+91 9811001111"),
            ("COM-012", "Arjun Saxena", "arjun.s@example.com", "+91 9811001112"),
            ("COM-013", "Divya Iyer", "divya.i@example.com", "+91 9811001113"),
            ("COM-014", "Karan Chopra", "karan.c@example.com", "+91 9811001114"),
            ("COM-015", "Tanvi Bhatia", "tanvi.b@example.com", "+91 9811001115"),
        ]
        target_rolls = {roll for roll, _, _, _ in students_data}

        # Clean up legacy/stale seeded students (COM-101..105, CS-001..005, 24BCSE*)
        for old_st in Student.query.all():
            if old_st.roll_number.upper() not in target_rolls:
                old_uid = old_st.user_id
                CorrectionRequest.query.filter_by(student_id=old_st.id).delete()
                LeaveRequest.query.filter_by(student_id=old_st.id).delete()
                AttendanceRecord.query.filter_by(student_id=old_st.id).delete()
                BatchStudent.query.filter_by(student_id=old_st.id).delete()
                db.session.delete(old_st)
                db.session.flush()
                if old_uid:
                    old_user = db.session.get(User, old_uid)
                    if old_user and old_user.is_student:
                        _delete_user_safely(old_user, admin_user.id)

        db.session.commit()

        # Also purge any orphaned STUDENT user accounts whose username/email might collide
        student_role = roles_map['STUDENT']
        for stu_user in User.query.filter_by(role_id=student_role.id).all():
            linked_st = Student.query.filter_by(user_id=stu_user.id).first()
            if not linked_st or linked_st.roll_number.upper() not in target_rolls:
                _delete_user_safely(stu_user, admin_user.id)
        db.session.commit()

        enrolled_students = []
        for roll, sname, semail, sphone in students_data:
            st = Student.query.filter_by(roll_number=roll).first()
            if not st:
                st = Student(
                    roll_number=roll,
                    student_name=sname,
                    email=semail,
                    mobile_number=sphone,
                    admission_date=date(2024, 8, 1),
                    status='Active'
                )
                db.session.add(st)
                db.session.flush()
            else:
                st.student_name = sname
                st.email = semail
                st.mobile_number = sphone
                st.status = 'Active'

            # Ensure active enrollment in Batch V(C)
            bs = BatchStudent.query.filter_by(batch_id=batch_vc.id, student_id=st.id).first()
            if not bs:
                bs = BatchStudent(
                    batch_id=batch_vc.id,
                    student_id=st.id,
                    roll_number_in_batch=roll,
                    joined_date=date(2024, 8, 1),
                    status='Active'
                )
                db.session.add(bs)
            else:
                bs.status = 'Active'
                bs.roll_number_in_batch = roll

            # Ensure active linked student user account with roll-number username
            had_user = bool(st.user_id and st.user)
            u_acc = st.ensure_user_account('Student@12345')
            u_acc.username = roll.lower()
            u_acc.email = semail.lower()
            u_acc.full_name = sname
            u_acc.is_active = True
            if had_user and not u_acc.password_hash:
                u_acc.set_password('Student@12345')

            enrolled_students.append(st)

        db.session.commit()

        # -------------------------------------------------------------
        # 9. SAMPLE TIMETABLE-ALIGNED ATTENDANCE SESSIONS (If empty)
        # -------------------------------------------------------------
        if AttendanceSession.query.filter_by(batch_id=batch_vc.id).count() == 0:
            rng = random.Random(2026)
            # Pick up to 2 recent non-Sunday dates before today
            past_days = []
            offset = 1
            while len(past_days) < 2 and offset <= 7:
                candidate_date = date.today() - timedelta(days=offset)
                if candidate_date.strftime('%A') in weekly_schedule:
                    past_days.append(candidate_date)
                offset += 1

            for idx, sess_date in enumerate(past_days):
                day_name = sess_date.strftime('%A')
                # Take Period 1 and Period 2 from that day's timetable
                for p_num, s_code, t_init, _ in weekly_schedule[day_name][:2]:
                    if not s_code or not t_init:
                        continue
                    subj = subject_map.get(s_code)
                    t_usr = teacher_map.get(t_init)
                    if not subj or not t_usr:
                        continue

                    existing_sess = AttendanceSession.query.filter_by(
                        batch_id=batch_vc.id,
                        subject_id=subj.id,
                        session_date=sess_date
                    ).first()
                    if existing_sess:
                        continue

                    sess = AttendanceSession(
                        batch_id=batch_vc.id,
                        subject_id=subj.id,
                        session_date=sess_date,
                        marked_by_id=t_usr.id,
                        remarks=f"Period {p_num} ({day_name})"
                    )
                    db.session.add(sess)
                    db.session.flush()

                    for st in enrolled_students:
                        # Give COM-001 at least one Absent record on the first session to test dispute flow
                        if idx == 0 and p_num == 1 and st.roll_number == 'COM-001':
                            rec_status = 'Absent'
                        else:
                            rec_status = 'Present' if rng.random() < 0.85 else 'Absent'
                        db.session.add(AttendanceRecord(
                            session_id=sess.id,
                            student_id=st.id,
                            status=rec_status
                        ))

            db.session.commit()

        Setting.set_value('seed_v3_com15_timetable', 'done', 'Synced timetable teachers and 15 COM students')
        Setting.set_value('schema_v4_substitute', 'done', 'Added substitute_sessions and substitute_records tables')
        print("Database seeding completed with timetable teachers and 15 COM students!", flush=True)

    if target_app:
        with target_app.app_context():
            run_seed()
    else:
        run_seed()


if __name__ == '__main__':
    import os
    os.environ['SKIP_AUTO_INIT'] = '1'
    from app import create_app
    config_name = os.environ.get('FLASK_CONFIG') or ('production' if os.environ.get('DATABASE_URL') else 'development')
    standalone_app = create_app(config_name)
    try:
        seed(standalone_app)
    except Exception as e:
        print("Warning: seed encountered an issue but continuing:", e, flush=True)
        import traceback
        traceback.print_exc()
