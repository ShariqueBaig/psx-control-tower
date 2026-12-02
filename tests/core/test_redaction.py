from ctower.core.redaction import redact


def test_cnic_hyphenated_and_plain():
    text = "CNIC: 35202-1234567-1 and also 3520212345671 on the form."
    out, n = redact(text)
    assert "35202-1234567-1" not in out and "3520212345671" not in out
    # same value in two formats -> same token
    assert out.count("[CNIC_1]") == 2
    assert n == 2


def test_distinct_values_get_distinct_tokens():
    out, n = redact("A: 35202-1111111-1, B: 42101-2222222-2, A again: 35202-1111111-1")
    assert out == "A: [CNIC_1], B: [CNIC_2], A again: [CNIC_1]"
    assert n == 3


def test_phone_formats():
    text = ("Phone: 0300-1234567; alt 0321 765 4321; intl +92 300 1234567; "
            "also +92-333-9876543 and 03331234000")
    out, n = redact(text)
    for raw in ["0300-1234567", "0321 765 4321", "+92 300 1234567", "+92-333-9876543", "03331234000"]:
        assert raw not in out
    # 0300-1234567 and +92 300 1234567 are the same number
    assert out.count("[PHONE_1]") == 2
    assert n == 5


def test_email_and_iban():
    text = "Email Ali.Raza@example.com.pk, IBAN PK36SCBL0000001123456702 / PK36 SCBL 0000 0011 2345 6702"
    out, n = redact(text)
    assert "[EMAIL_1]" in out and "example.com" not in out
    assert out.count("[IBAN_1]") == 2
    assert "SCBL" not in out
    assert n == 3


def test_dates_prices_and_ids_untouched():
    text = ("Trade date 2026-10-20 at 10:15:02, price PKR 1,234,567.89, qty 125000, "
            "order 1234567890123456, ref TRD3520212345671, ratio 0.1234567")
    out, n = redact(text)
    assert out == text
    assert n == 0


def test_empty():
    assert redact("") == ("", 0)
