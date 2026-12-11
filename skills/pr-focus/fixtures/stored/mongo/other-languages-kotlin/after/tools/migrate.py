from org.bson import Document


@Document("loans")
class Loan:
    code: str


def setup(db):
    db.loans.createIndex("code")
