"""Request/response models.

Every constraint here MIRRORS a DB CHECK from schema.sql. The DB constraint is
the backstop; this layer exists so a bad payload returns 422/400 with a readable
reason instead of a 500 from a constraint violation.

`is_seed` and `status` are deliberately absent from every input model — they are
not settable over the API. A client cannot forge a demo row or self-approve.
"""
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

# The 8 categories of course_requirements v2. Reviews in the 4 newer ones fill
# the gaps the AI advisor and Quick Match currently cover from specs only.
# 'Other' ("Lain-lain" on the site) is for a course that fits none of them: it
# has no course_requirements row, so it never sets laptop needs.
CourseCategory = Literal['CS', 'Data-Science-AI', 'Engineering', 'Architecture', 'Art-Design',
                         'Multimedia-Film', 'Health-Medicine', 'Business-Humanities', 'Other']
TipCategory = Literal['CS', 'Engineering', 'Art-Design', 'Business-Humanities', 'General']


def _clean(value: Optional[str]) -> Optional[str]:
    """Strip control characters and surrounding whitespace.

    Stored text is rendered into the DOM by the client. The client escapes, but
    stripping C0/C1 controls here keeps junk out of the DB in the first place.
    """
    if value is None:
        return None
    out = ''.join(ch for ch in value if ch == '\n' or ch == '\t' or ord(ch) >= 32)
    return out.strip()


class SubmissionIn(BaseModel):
    # Honeypot: real users never see or fill this. Bots fill every field.
    website: str = Field('', max_length=200)

    name: str = Field(..., min_length=1, max_length=60)
    university: str = Field(..., min_length=1, max_length=120)
    course: str = Field(..., min_length=1, max_length=160)
    courseCategory: CourseCategory
    laptopBrand: str = Field(..., min_length=1, max_length=40)
    laptopModel: str = Field(..., min_length=1, max_length=80)
    cpu: Optional[str] = Field(None, max_length=80)
    gpu: Optional[str] = Field(None, max_length=80)
    ramGb: int = Field(..., ge=2, le=256)
    storageGb: int = Field(..., ge=64, le=8192)
    priceRm: int = Field(..., ge=500, le=30000)
    rating: int = Field(..., ge=1, le=5)
    reviewText: str = Field(..., min_length=1, max_length=2000)

    @field_validator('name', 'university', 'course', 'laptopBrand',
                     'laptopModel', 'cpu', 'gpu', 'reviewText')
    @classmethod
    def clean_text(cls, v):
        cleaned = _clean(v)
        if cleaned == '':
            raise ValueError('must not be blank after trimming')
        return cleaned


class QuestionIn(BaseModel):
    website: str = Field('', max_length=200)  # honeypot

    questionTitle: str = Field(..., min_length=1, max_length=200)
    questionBody: str = Field(..., min_length=1, max_length=2000)
    askedBy: str = Field(..., min_length=1, max_length=60)
    courseTag: Optional[str] = Field(None, max_length=60)

    @field_validator('questionTitle', 'questionBody', 'askedBy', 'courseTag')
    @classmethod
    def clean_text(cls, v):
        cleaned = _clean(v)
        if cleaned == '':
            raise ValueError('must not be blank after trimming')
        return cleaned


class AnswerIn(BaseModel):
    website: str = Field('', max_length=200)  # honeypot

    answerBody: str = Field(..., min_length=1, max_length=2000)
    answeredBy: str = Field(..., min_length=1, max_length=60)

    @field_validator('answerBody', 'answeredBy')
    @classmethod
    def clean_text(cls, v):
        cleaned = _clean(v)
        if cleaned == '':
            raise ValueError('must not be blank after trimming')
        return cleaned


class SubmissionOut(BaseModel):
    id: str
    name: str
    university: str
    course: str
    courseCategory: str
    laptopBrand: str
    laptopModel: str
    cpu: Optional[str]
    gpu: Optional[str]
    ramGb: int
    storageGb: int
    priceRm: int
    rating: int
    reviewText: str
    helpfulCount: int
    isSeed: bool
    createdAt: datetime
    hasPhoto: bool = False


class AnswerOut(BaseModel):
    id: str
    answerBody: str
    answeredBy: str
    createdAt: datetime


class QuestionOut(BaseModel):
    id: str
    questionTitle: str
    questionBody: str
    askedBy: str
    courseTag: Optional[str]
    isSeed: bool
    createdAt: datetime
    answers: list[AnswerOut]


class TipOut(BaseModel):
    id: str
    title: str
    content: str
    category: str
    icon: Optional[str]


class CourseRequirementOut(BaseModel):
    category: str
    minRamGb: int
    needsDiscreteGpu: bool
    minStorageGb: int
    description: str
    typicalSoftware: list[str] = []
    supportedOs: list[str] = []
    sourceUrls: list[str] = []
