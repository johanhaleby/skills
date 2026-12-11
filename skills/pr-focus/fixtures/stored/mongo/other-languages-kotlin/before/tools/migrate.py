from org.bson import Document


@Document("loans")
class Loan:
    isbn: str


def setup(db):
    db.loans.createIndex("isbn")
